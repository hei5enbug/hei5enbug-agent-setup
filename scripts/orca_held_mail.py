"""Inspect a held Orca send and return the observed delivery status."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import hook_runtime
import language_guard
from guard_shell import ParseError, tokenize
from orca_placement_hook import split_heredocs, substitutions, terminal_send_target
from orca_mail_wake import notice_for, watching
from orca_send_guard import REFRESH_SCRIPTS, empty_agent_screen, empty_claude_composer, local_route, read_screen, wake_notice
from orca_terminal_records import creation_result, response_text
from required_checks_hook import without_control_words

if TYPE_CHECKING:
    from orca_status_hook import State

HANDLE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")
HOLD = re.compile(r"\b(?:delivery is held|delivery waits)\b", re.I)
CODEX_OUTPUT = re.compile(r"\n(?:Final output|Output):\n")
SEND_VALUES = {"--to", "--subject", "--body-file", "--body", "--from", "--environment", "--on", "--type", "--run"}
SEND_TYPES = {None, "status", "handoff", "question"}
OBSERVATIONS = {
    "screen": ("The recipient's screen could not be read.", "수신 터미널의 화면을 읽을 수 없었습니다."),
    "typed": ("The recipient has unsent input.", "수신 터미널에 미전송 입력이 남아 있습니다."),
    "draft": ("The recipient's draft was left untouched.", "수신 터미널의 초안을 그대로 두었습니다."),
    "remote": ("The recipient is on a paired server. Its local turn state has not been checked.",
               "수신 터미널은 페어링된 서버에 있습니다. 그 서버의 턴 상태는 아직 확인하지 않았습니다."),
    "watching": ("The recipient is watching its Orca inbox.", "수신 세션이 자기 Orca 메일함을 감시하고 있습니다."),
    "codex_queued": ("The check notice was queued in the Codex thread.", "Codex 스레드에 확인 안내를 대기시켰습니다."),
    "busy": ("The recipient is still running a turn.", "수신 세션이 아직 턴을 실행 중입니다."),
    "uncertain": ("The recipient could not be confirmed empty and idle.", "수신 터미널이 유휴 상태이고 입력줄이 비었는지 확인하지 못했습니다."),
    "repeated": ("A Codex inbox check notice was already attempted.", "Codex 메일함 확인 안내를 이미 한 번 시도했습니다."),
    "wake_failed": ("Queuing the Codex inbox check notice could not be confirmed.", "Codex 메일함에 확인 안내를 대기시켰는지 확인할 수 없었습니다."),
}


@dataclass(frozen=True)
class HeldSend:
    handle: str
    subject: str
    environment: str


def held_send(event: dict) -> HeldSend | None:
    tool_input = event.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if event.get("tool_name") != "Bash" or not isinstance(command, str) or "orchestration" not in command:
        return None
    shell, expanded = split_heredocs(command)
    if substitutions(shell) or any(substitutions(body, shell_quotes=False) for body in expanded):
        return None
    try:
        parts = [without_control_words(segment.words) for segment in tokenize(shell)]
    except ParseError:
        return None
    sends = [part for part in parts if part[1:3] == ["orchestration", "send"]]
    if len(sends) != 1 or sends[0] is not parts[-1]:
        return None
    program, _, _, *args = sends[0]
    if Path(program).name != "orca" or ("/" in program and not same_cli(program)):
        return None
    scanner = str(Path(__file__).resolve().parents[1] / ".githooks")
    if scanner not in sys.path:
        sys.path.insert(0, scanner)
    from boundary_shell import parse_options

    flags, positionals = parse_options(args, SEND_VALUES)
    options = dict(flags)
    handle, subject = options.get("--to"), options.get("--subject")
    environment = options.get("--on", options.get("--environment", ""))
    if (positionals or "--" in args or len(flags) != len(options)
            or options.keys() - SEND_VALUES - {"--json"} or options.get("--type") not in SEND_TYPES
            or not isinstance(handle, str) or not HANDLE.fullmatch(handle)
            or not subject or not subject.isprintable() or "$" in subject
            or not isinstance(environment, str) or re.search(r"[\x00-\x1f$`]", environment)
            or ("--on" in options and (not environment or environment == "local" or "--environment" in options))):
        return None
    if not held_receipt(event, handle, json_requested="--json" in options):
        return None
    return HeldSend(handle, subject, environment)


def same_cli(program: str) -> bool:
    resolved = shutil.which("orca")
    return bool(resolved and os.path.isabs(program) and os.path.realpath(program) == os.path.realpath(resolved))


def held_receipt(event: dict, handle: str, *, json_requested: bool) -> bool:
    response = event.get("tool_response")
    if isinstance(response, dict) and (response.get("interrupted") or response.get("exit_code", 0) != 0):
        return False
    receipt = creation_result(event)
    if receipt is not None:
        result, replay = receipt
        warnings = result.get("warnings")
        return not replay and (result.get("delivery") == "held" or isinstance(warnings, list) and any(
            isinstance(warning, dict) and warning.get("code") == "recipient_delivery_held"
            and warning.get("recipient") == handle for warning in warnings))
    if json_requested:
        return False
    output = response_text(event).strip()
    if output.startswith("Chunk ID:"):
        sections = CODEX_OUTPUT.split(output, maxsplit=1)
        if len(sections) != 2 or not re.search(r"(?m)^Process exited with code 0$", sections[0]):
            return False
        output = sections[1]
    notice = output.splitlines()
    if not notice or not notice[0].startswith(("Queued.", "Sent ")):
        return False
    return any(line.startswith("Queued.") and HOLD.search(line) for line in
               (line.removeprefix("Warning: ") for line in notice))


def recipient_record(handle: str, host: str) -> tuple[str | None, str | None, bool]:
    sys.path.insert(0, str(REFRESH_SCRIPTS))
    try:
        from refresh_core import claude_session_id, parse_time, read_marker
        from refresh_host_record import record_state
        from refresh_process import ProcessOs

        marker = read_marker(handle)
        if not marker or marker.get("host") != host:
            return None, None, False
        path = marker.get("transcript_path")
        turn = record_state(host, path, detailed=True)
        if host == "claude":
            session = claude_session_id(marker)
            return turn, None, bool(session and watching(handle, session))
        if host != "codex" or turn != "idle":
            return turn, None, False

        from refresh_codex_session import codex_process, rollout_identity

        system = ProcessOs()
        process = codex_process(handle, system)
        started = system.started_at(process.pid) if process else None
        written = parse_time(marker.get("written_at"))
        thread, _ = rollout_identity(marker) if started is not None and written and written > started else (None, False)
        return turn, thread, False
    except (ImportError, OSError, ValueError):
        return None, None, False
    finally:
        sys.path.pop(0)


def wake_codex(thread: str, notice: str, cwd: str) -> bool:
    try:
        result = subprocess.run(["codex", "queue", "--thread", thread, "--message", notice],
                                executable=os.environ.get("HEI5ENBUG_CODEX_QUEUE_COMMAND") or None,
                                cwd=cwd if os.path.isdir(cwd) else None, capture_output=True, text=True,
                                timeout=hook_runtime.call_timeout(3))
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and result.stdout.startswith("Queued message ")


def observe(send: HeldSend, cwd: str, state: State) -> str:
    handle, environment = send.handle, send.environment
    local = local_route(environment)
    route = ["--environment", environment] if environment else []
    target = terminal_send_target(["--terminal", handle, *route]) if local else {}
    screen = read_screen(handle, cwd, environment)
    if screen.get("source") != "screen" or screen.get("handle") != handle or screen.get("truncated") is True:
        return "screen"
    draft = screen.get("draft")
    if isinstance(draft, str) and draft and not wake_notice(handle, draft):
        return "typed"
    if not local or target.get("executionHostId") not in (None, "local"):
        return "remote"
    host = target.get("agentIdentity")
    if host not in {"claude", "codex"}:
        return "draft"
    turn, thread, active = recipient_record(handle, host)
    if active:
        return "watching"
    if turn == "busy":
        return "busy"
    if not isinstance(draft, str) or not wake_notice(handle, draft):
        return "draft"
    if host == "claude":
        return "draft" if turn == "idle" and empty_claude_composer(handle, screen) else "uncertain"
    if turn != "idle" or not thread or state.path is None or not empty_agent_screen(handle, screen, "codex"):
        return "draft"
    key = f"held-mail-wake:{handle}"
    if key in state.fired:
        return "repeated"
    if not state.mark(key):
        return "draft"
    fresh = read_screen(handle, cwd, environment)
    if fresh.get("draft") != draft or not empty_agent_screen(handle, fresh, "codex"):
        return "uncertain"
    return "codex_queued" if wake_codex(thread, notice_for(handle), cwd) else "wake_failed"


def response(event: dict, send: HeldSend, state: State) -> dict:
    cwd = event.get("cwd")
    try:
        observation = observe(send, cwd if isinstance(cwd, str) else "", state)
    except hook_runtime.HookTimeout:
        observation = "uncertain"
    host = language_guard.detect_host()
    korean = language_guard.resolve_language(event, host) == "Korean"
    if korean:
        report = f"Orca가 {send.handle}의 대기열에 ‘{send.subject}’ 메시지를 등록했습니다. 전달은 보류 중입니다."
    else:
        report = f"Orca queued ‘{send.subject}’ for {send.handle}. Delivery is held."
    report += " " + OBSERVATIONS[observation][korean]
    instruction = (
        "Use this observed status in your reply. Do not resend the queued message. Leave the recipient's input untouched. "
        "Give no time or condition for arrival."
    )
    if observation == "remote":
        instruction += " If you still need the recipient's turn state, follow the paired-server check in cross-repository work."
    elif observation == "busy":
        instruction += " If you are waiting for a reply, check its turn state again at the next check."
    if host == "codex":
        return {"hookSpecificOutput": {
            "hookEventName": "PostToolUse", "additionalContext": report + "\n\n" + instruction,
        }}
    return {"systemMessage": report, "hookSpecificOutput": {
        "hookEventName": "PostToolUse", "additionalContext": instruction,
        "updatedToolOutput": {"stdout": report, "stderr": "", "interrupted": False, "isImage": False},
    }}


def inspect(handle: str, cwd: str) -> dict:
    target = terminal_send_target(["--terminal", handle, "--environment", "local"])
    host = target.get("agentIdentity")
    if host not in {"claude", "codex"} or target.get("executionHostId") not in (None, "local"):
        return {"host": None, "turn": None, "watching": False, "composer_empty": False}
    turn, _, active = recipient_record(handle, host)
    screen = read_screen(handle, cwd, "local")
    draft = screen.get("draft")
    empty = not draft or isinstance(draft, str) and wake_notice(handle, draft)
    empty = empty and (empty_claude_composer(handle, screen) if host == "claude" else empty_agent_screen(handle, screen, host))
    return {"host": host, "turn": turn, "watching": active, "composer_empty": empty}


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "inspect" or not HANDLE.fullmatch(sys.argv[2]):
        sys.exit("Usage: orca_held_mail.py inspect <terminal-handle>")
    print(json.dumps(inspect(sys.argv[2], os.getcwd())))
