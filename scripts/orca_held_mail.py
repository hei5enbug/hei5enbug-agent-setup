"""Inspect a held Orca send and return the observed delivery status."""

from __future__ import annotations

import os
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import hook_runtime
import language_guard
from orca_placement_hook import orca_result, substitutions, terminal_send_target
from orca_send_guard import empty_claude_composer, local_route, read_screen, wake_attempt_key, wake_notice
from orca_terminal_records import creation_result, response_text
from required_checks_hook import split_segments

if TYPE_CHECKING:
    from orca_status_hook import State

HANDLE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")
HOLD = re.compile(r"\b(?:delivery is held|delivery waits)\b", re.I)
CODEX_OUTPUT = re.compile(r"\n(?:Final output|Output):\n")
SEND_VALUES = {"--to", "--subject", "--body-file", "--body", "--from", "--environment", "--type"}
SEND_TYPES = {None, "status", "handoff", "question"}
OBSERVATIONS = {
    "screen": ("The recipient's screen could not be read.", "수신 터미널의 화면을 읽을 수 없었습니다."),
    "typed": ("The recipient has unsent input.", "수신 터미널에 미전송 입력이 남아 있습니다."),
    "draft": ("The recipient's draft was left untouched.", "수신 터미널의 초안을 그대로 두었습니다."),
    "uncertain": ("The recipient could not be confirmed empty and idle.", "수신 터미널이 유휴 상태이고 입력줄이 비었는지 확인하지 못했습니다."),
    "repeated": ("A wake was already attempted for this terminal.", "이 터미널에 깨우기를 이미 한 번 시도했습니다."),
    "wake_failed": ("The wake notice submission could not be confirmed.", "깨우기 알림 제출을 확인할 수 없었습니다."),
    "recheck": ("The screen could not be read after submitting the wake notice.", "깨우기 알림을 제출한 뒤 화면을 읽을 수 없었습니다."),
    "stuck": ("The wake notice remains in the draft after one submission.", "깨우기 알림을 한 번 제출했으나 여전히 초안에 남아 있습니다."),
    "cleared": ("The wake notice cleared from the draft after one submission.", "깨우기 알림을 한 번 제출한 뒤 초안에서 사라졌습니다."),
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
    try:
        parts = [part for part in split_segments(command) if part]
    except ValueError:
        return None
    if not parts or substitutions(command):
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
    environment = options.get("--environment", "")
    if (positionals or "--" in args or len(flags) != len(options)
            or options.keys() - SEND_VALUES - {"--json"} or options.get("--type") not in SEND_TYPES
            or not isinstance(handle, str) or not HANDLE.fullmatch(handle)
            or not subject or not subject.isprintable() or "$" in subject
            or not isinstance(environment, str) or re.search(r"[\x00-\x1f$`]", environment)):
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


def observe(send: HeldSend, cwd: str, state: State) -> str:
    handle, environment = send.handle, send.environment
    local = local_route(environment)
    key = wake_attempt_key(handle)
    if local and key in state.fired:
        return "repeated"
    route = ["--environment", environment] if environment else []
    target = terminal_send_target(["--terminal", handle, *route]) if local else {}
    screen = read_screen(handle, cwd, environment)
    if screen.get("source") != "screen" or screen.get("handle") != handle or screen.get("truncated") is True:
        return "screen"
    draft = screen.get("draft")
    if isinstance(draft, str) and draft and not wake_notice(handle, draft):
        return "typed"
    if not (local and target.get("agentIdentity") == "claude" and target.get("executionHostId") in (None, "local")):
        return "draft"
    if not isinstance(draft, str) or not wake_notice(handle, draft):
        return "draft"
    if state.path is None or not empty_claude_composer(handle, screen, require_idle=True):
        return "uncertain"
    if not state.mark(key):
        return "uncertain"
    result = orca_result(cwd, "terminal", "send", "--terminal", handle, "--text", draft, "--enter", *route)
    if result is None:
        return "wake_failed"
    after = read_screen(handle, cwd, environment)
    if after.get("source") != "screen" or after.get("handle") != handle or after.get("truncated") is True:
        return "recheck"
    if after.get("draft") == draft:
        return "stuck"
    return "cleared" if "draft" in after else "recheck"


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
        "Use this observed status in your reply. Leave the terminal and the queued message alone. "
        "A changed draft does not confirm delivery. Give no time or condition for arrival."
    )
    if host == "codex":
        return {"continue": False, "stopReason": report, "reason": report + "\n\n" + instruction}
    return {"systemMessage": report, "hookSpecificOutput": {
        "hookEventName": "PostToolUse", "additionalContext": instruction,
        "updatedToolOutput": {"stdout": report, "stderr": "", "interrupted": False, "isImage": False},
    }}
