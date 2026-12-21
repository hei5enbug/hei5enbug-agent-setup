"""Per-request counts of delegated runs and retries, their caps, and the parallel limit check for a launch.

One count per user request is kept in the approval state file of the session that received the prompt. The plugin
agent hook, the Codex agent hook, and the role runner all admit a launch through `admit`, so every layer adds to the
same count. A cap of 0 turns it off. The defaults come from `config/request-distribution.json`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import approval_state
import parallel_limit
import plugin_toggles
from approval_state_store import session_key

ROOT = Path(__file__).resolve().parents[1]
DISTRIBUTION_PATH = ROOT / "config" / "request-distribution.json"
RUN_CAP_KEY = "request_run_cap"
RETRY_CAP_KEY = "request_retry_cap"
CAP_MARKER = "Request cap reached"
LIMIT_MARKER = "Parallel limit reached"
ROLE_PREFIX = "role:"
HOSTS = ("claude", "codex")

CAP_MESSAGE = (
    CAP_MARKER + ": this request has {count} {what} and the cap `{option}` is {cap}, so this launch is denied. "
    "Start no further agent or role runner run for this request; work that is already running may finish. Report the "
    "request as stopped, with what is done and what remains, never as done. The next user prompt, or the next turn after this one ends, starts a new "
    "count, and the user can raise `{option}`."
)
LIMIT_MESSAGE = (
    LIMIT_MARKER + ": this request has {running} active runs and the user chose a limit of {limit}. "
    "Start this run as soon as a running run ends. Do not poll or ask the user."
)


def default_caps() -> dict[str, int]:
    """The shipped default of each cap from the committed distribution record; 0 when the record is unreadable."""
    try:
        record = json.loads(DISTRIBUTION_PATH.read_text(encoding="utf-8"))
        runs, retries = record["run_cap_default"], record["retry_cap_default"]
    except (OSError, ValueError, KeyError, TypeError):
        return {RUN_CAP_KEY: 0, RETRY_CAP_KEY: 0}
    return {RUN_CAP_KEY: runs if type(runs) is int and runs >= 0 else 0, RETRY_CAP_KEY: retries if type(retries) is int and retries >= 0 else 0}


def cap(key: str, host: str | None = None) -> int:
    """The cap an option sets for a host, this process's host when none is given: its digits, 0 for an off value, and the
    shipped default when it is unset or invalid."""
    text = os.environ.get(plugin_toggles.variable_name(key, host or plugin_toggles.detect_host()), "").strip().casefold()
    if text in plugin_toggles.OFF_VALUES:
        return 0
    return int(text) if text.isdigit() else default_caps()[key]


def identity(event_session: object = None) -> tuple[str, str] | None:
    """The host and session that received the user's prompt: the parent a role runner child names, else this session."""
    parent = approval_state.parent_session()
    if parent is not None:
        return parent
    key = session_key(event_session)
    return (plugin_toggles.detect_host(), key) if key else None


def identity_from_text(text: object) -> tuple[str, str] | None:
    """The identity of a `host:session` text such as the one a role runner passes to its children."""
    host, separator, session = text.partition(":") if isinstance(text, str) else ("", "", "")
    return (host, session) if separator and host in HOSTS and session_key(session) else None


def label(who: tuple[str, str]) -> str:
    return f"{who[0]}:{who[1]}"


def reset(who: tuple[str, str], *, new_prompt: bool = False) -> None:
    """Reset caps at a prompt or Stop and rotate the parallel choice only at a prompt."""
    def change(data):
        data["request_budget"] = {"runs": 0, "retries": 0, "last": {}}

    with parallel_limit.locked() as path:
        approval_state._mutate(who[0], who[1], change)
        if new_prompt:
            parallel_limit.start_request(path, label(who))


def running_launches(who: tuple[str, str], alive=parallel_limit.pid_alive) -> int:
    """The launches of this session's current request that are still running, such as a role runner or agent left in
    the background; a launch an earlier request left running does not count."""
    session = label(who)
    with parallel_limit.locked() as path:
        entries = parallel_limit.live_entries(parallel_limit.read_entries(path), parallel_limit.now(), alive)
        prompt, _ = parallel_limit.read_request(parallel_limit.request_path(path, session))
    return sum(entry["session"] == session and entry.get("prompt") == prompt for entry in entries)


def counts(who: tuple[str, str]) -> dict:
    return approval_state._load(who[0], who[1])["request_budget"]


def cap_denial(budget: dict, kind: str, run_cap: int, retry_cap: int) -> str | None:
    if run_cap and budget["runs"] >= run_cap:
        return CAP_MESSAGE.format(count=budget["runs"], what="delegated runs", option=RUN_CAP_KEY, cap=run_cap)
    if retry_cap and budget["last"].get(kind) == "error" and budget["retries"] >= retry_cap:
        return CAP_MESSAGE.format(count=budget["retries"], what="retries", option=RETRY_CAP_KEY, cap=retry_cap)
    return None


def admit(
    who: tuple[str, str], kind: str, run_id: str, *, background: bool = False, pid: int | None = None,
    now: float | None = None, alive=parallel_limit.pid_alive,
) -> str | None:
    """Count a launch and register it as running, or return the denial message and change nothing.

    `kind` names the agent type, or `role:<role>` for a role runner run: the same kind launched after an error is a retry.
    Two launches at once are admitted one after the other, so the cap and the limit hold under a race.
    """
    run_cap, retry_cap = cap(RUN_CAP_KEY, who[0]), cap(RETRY_CAP_KEY, who[0])
    session = label(who)
    owner_pid = os.getpid() if pid is None else pid
    with parallel_limit.locked() as path:
        moment = parallel_limit.now() if now is None else now
        entries = parallel_limit.live_entries(parallel_limit.read_entries(path), moment, alive)
        prompt, limit = parallel_limit.read_request(parallel_limit.request_path(path, session))
        if limit:
            running = sum(entry["session"] == session and entry.get("prompt") == prompt for entry in entries)
            if running >= limit:
                return cap_denial(counts(who), kind, run_cap, retry_cap) or LIMIT_MESSAGE.format(
                    running=running, limit=limit,
                )
        verdict: dict = {}

        def change(data):
            budget = data["request_budget"]
            reason = cap_denial(budget, kind, run_cap, retry_cap)
            if reason is None:
                budget["retries"] += 1 if budget["last"].get(kind) == "error" else 0
                budget["runs"] += 1
                budget["last"][kind] = "running"
            verdict["reason"] = reason

        approval_state._mutate(who[0], who[1], change)
        reason = verdict.get("reason")
        if reason is None and "reason" in verdict:
            entry = {"id": run_id, "session": session, "prompt": prompt, "pid": owner_pid, "started": moment,
                     "owner_start": parallel_limit.process_start_identity(owner_pid), "background": background}
            entries = parallel_limit.add_entry(entries, entry)
        parallel_limit.write_entries(path, entries)
    return reason


def finish(
    who: tuple[str, str], kind: str, run_id: str, *, ok: bool, agent_id: str | None = None,
) -> None:
    """Record the launch result and bind a successful background launch to its agent."""
    def change(data):
        if data["request_budget"]["last"].get(kind) == "running":
            data["request_budget"]["last"][kind] = "ok" if ok else "error"
    approval_state._mutate(who[0], who[1], change)
    with parallel_limit.locked() as path:
        entries = parallel_limit.read_entries(path)
        session = label(who)
        for index, entry in enumerate(entries):
            if entry["id"] != run_id or entry["session"] != session:
                continue
            if ok and entry.get("background") and agent_id not in entry.get("stopped_agents", []):
                entry["agent_id"] = agent_id
                entry.pop("stopped_agents", None)
            else:
                entries.pop(index)
            parallel_limit.write_entries(path, entries)
            return


def end_background(who: tuple[str, str], agent_id: str) -> None:
    """Release the matching background launch or remember a stop whose launch response is still pending."""
    session = label(who)
    with parallel_limit.locked() as path:
        entries = parallel_limit.read_entries(path)
        background = [entry for entry in entries if entry["session"] == session and entry.get("background")]
        matched = [entry for entry in background if entry.get("agent_id") == agent_id]
        if matched:
            parallel_limit.write_entries(path, [entry for entry in entries if entry not in matched])
            return
        pending = [entry for entry in background if "agent_id" not in entry]
        if pending:
            for entry in pending:
                stopped = entry.setdefault("stopped_agents", [])
                if agent_id not in stopped:
                    stopped.append(agent_id)
            parallel_limit.write_entries(path, entries)
