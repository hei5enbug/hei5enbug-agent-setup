"""Report memory guidance and apply request caps and user-chosen parallel limits to agent launches."""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import herdr_core
import hook_runtime
import parallel_limit
import plugin_toggles
import request_budget

AGENT_TOOLS = frozenset({"Agent", "Task", "spawn_agent"})
REFRESH_SCRIPT = Path(__file__).resolve().parents[1] / "skills/orca-plugin-refresh/scripts/orca_plugin_refresh.py"


def deny(reason: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}


def agent_kind(tool_input: object) -> str:
    fields = tool_input if isinstance(tool_input, dict) else {}
    return str(fields.get("subagent_type") or fields.get("agent_type") or "default")


def runs_in_background(event: dict) -> bool:
    if event.get("tool_name") == "spawn_agent" or plugin_toggles.detect_host() == "codex":
        return True
    tool_input = event.get("tool_input")
    return isinstance(tool_input, dict) and tool_input.get("run_in_background") is True


def response_fields(response: object) -> dict:
    if isinstance(response, str):
        try:
            response = json.loads(response)
        except ValueError:
            return {}
    return response if isinstance(response, dict) else {}


def response_failed(response: object) -> bool:
    """Whether a tool response says the launch failed."""
    fields = response_fields(response)
    return bool(fields.get("is_error") or fields.get("error"))


def start_memory_sweep(mode: str, session_id: str) -> None:
    state = parallel_limit.state_dir().parent / "orca-plugin-refresh"
    try:
        state.mkdir(parents=True, mode=0o700, exist_ok=True)
        fd = os.open(state / "memory-sweep.lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            subprocess.Popen(
                [sys.executable, str(REFRESH_SCRIPT), "memory-sweep", "--mode", mode,
                 "--initiator", os.environ.get("ORCA_TERMINAL_HANDLE", ""),
                 "--session-id", session_id, "--lock-fd", str(fd)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                start_new_session=True, pass_fds=(fd,),
            )
        finally:
            os.close(fd)
    except OSError:
        pass


def memory_sweep_notices() -> list[str]:
    directory = parallel_limit.state_dir().parent / "memory-resume-notices"
    notices = []
    if not directory.is_dir():
        return notices
    for path in sorted(directory.glob("*.txt")):
        claimed = path.with_suffix(".claimed")
        try:
            path.rename(claimed)
            notice = claimed.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        claimed.unlink(missing_ok=True)
        notices.append(notice)
    return notices


NOTIFICATION_PREFIX = "<task-notification"


def on_prompt(event: dict, who: tuple[str, str]) -> dict | None:
    if event.get("agent_id") or request_budget.approval_state.parent_session() is not None:
        return None
    # A completion notice, and text that only Herdr typed for another session, continue the same request and its counts.
    prompt = str(event.get("prompt") or "").strip()
    if not prompt.startswith(NOTIFICATION_PREFIX) and (not prompt or herdr_core.without_messages(prompt)):
        request_budget.reset(who, new_prompt=True)
    runs, reason, counters, available, pressure = parallel_limit.measure_memory_guidance(event.get("cwd") or ".")
    if pressure is not None and pressure >= parallel_limit.PRESSURE_WARNING:
        mode = plugin_toggles.option_value("memory_resume")
        if not mode and who[0] == "codex":
            saved, _ = plugin_toggles.saved_options(("memory_resume",))
            mode = saved.get("memory_resume")
        if mode != "off":
            start_memory_sweep("on" if mode == "on" else "log", who[1])
    cpu = max(1, counters.cpu_count - 1) if counters.cpu_count else "unknown"
    load = f"{counters.load_average:g}" if counters.load_average is not None else "unknown"
    host = parallel_limit.host_limit(who[0]) or "unknown"
    line = (
        f"Memory recommendation: {runs} parallel runs ({reason}). The plugin enforces only a parallel limit "
        f"chosen by the user for this request. CPU capacity: {cpu}. Load average: {load}. "
        f"Host limit: {host}. Parallel choice session: `{request_budget.label(who)}`."
    )
    below_start_threshold = available is not None and available < parallel_limit.memory_threshold_mb()
    if below_start_threshold or runs == 1 or (pressure or 0) >= parallel_limit.PRESSURE_WARNING:
        line += f"\nBefore memory-heavy work, read `{parallel_limit.REMOTE_COMPUTE_REFERENCE}`."
    for notice in memory_sweep_notices():
        line += f"\n{notice}"
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": line}}


def on_stop(event: dict, who: tuple[str, str]) -> None:
    """Reset the main session's run and retry caps for its next turn, unless a launch of this request still runs in
    the background: the turn its completion notice starts continues the same request."""
    if event.get("agent_id") or request_budget.approval_state.parent_session() is not None:
        return None
    if request_budget.running_launches(who):
        return None
    request_budget.reset(who)


def on_launch(event: dict, who: tuple[str, str]) -> dict | None:
    run_id = str(event.get("tool_use_id") or uuid.uuid4())
    reason = request_budget.admit(
        who, agent_kind(event.get("tool_input")), run_id, background=runs_in_background(event),
        pid=parallel_limit.host_pid(),
    )
    return deny(reason) if reason else None


def on_end(event: dict, who: tuple[str, str]) -> None:
    response = response_fields(event.get("tool_response"))
    failed = event.get("hook_event_name") == "PostToolUseFailure" or response_failed(response)
    agent_id = response.get("agentId") or response.get("agent_id")
    request_budget.finish(
        who, agent_kind(event.get("tool_input")), str(event.get("tool_use_id") or ""), ok=not failed,
        agent_id=agent_id if isinstance(agent_id, str) else None,
    )


def handle(event: dict) -> dict | None:
    name = event.get("hook_event_name")
    who = request_budget.identity(event.get("session_id"))
    if who is None:
        return None
    if name == "UserPromptSubmit":
        return on_prompt(event, who)
    if name == "Stop":
        return on_stop(event, who)
    if name == "SubagentStop":
        agent_id = event.get("agent_id")
        if isinstance(agent_id, str) and agent_id:
            request_budget.end_background(who, agent_id)
        return None
    if event.get("tool_name") not in AGENT_TOOLS:
        return None
    if name == "PreToolUse":
        return on_launch(event, who)
    if name in ("PostToolUse", "PostToolUseFailure"):
        on_end(event, who)
    return None


def main() -> int:
    try:
        event = json.load(sys.stdin)
    except (OSError, ValueError):
        return 0
    if not isinstance(event, dict) or plugin_toggles.detect_host() not in request_budget.HOSTS:
        return 0
    output = handle(event)
    if output:
        print(json.dumps(output, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(hook_runtime.run("request_budget_hook.py", main))
