"""PreToolUse check for text sent to an Orca agent's terminal input."""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from pathlib import Path

import hook_runtime
from orca_placement_hook import deny, event_cwd, orca_arguments, orca_result, routing_value, terminal_send_target
from orca_placement_hook import substitutions, texts_to_check
from required_checks import shell_targets
from required_checks_hook import command_of, split_segments

REFRESH_SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orca-plugin-refresh" / "scripts"
HOST_COMMAND = re.compile(r"/[A-Za-z0-9:-]+(?: [^\r\n]*)?")
SEND_VALUES = frozenset({"--terminal", "--environment", "--on", "--text", "--pairing-code"})
WAKE_FLAGS = {"--terminal", "--text", "--enter"}
WAKE_OPTIONAL_FLAGS = {"--json"}
WAKE_NOTICE = re.compile(
    r"You have [1-9][0-9]* orchestration messages?\. Run `orca orchestration check"
    r"(?: --run [A-Za-z0-9_][A-Za-z0-9_-]*)? --terminal (?P<handle>[A-Za-z0-9._:-]+)`\."
)


def screen_occupied(lines: list[str]) -> bool:
    sys.path.insert(0, str(REFRESH_SCRIPTS))
    try:
        from refresh_dialog import dialog_open
        from refresh_screen import input_state, screen_host
    finally:
        sys.path.pop(0)
    host = screen_host(lines)
    return dialog_open(lines) or (host is not None and input_state(host, lines) == "text")


def read_screen(handle: str, cwd: str, environment: str) -> dict:
    route = ["--environment", environment] if environment else []
    result = orca_result(cwd, "terminal", "read", "--terminal", handle, "--screen", *route) or {}
    screen = result.get("terminal")
    return screen if isinstance(screen, dict) and screen.get("source") != "screen-unavailable" else {}


def empty_agent_screen(handle: str, screen: dict, host: str) -> bool:
    lines = screen.get("tail")
    if (screen.get("source") != "screen" or screen.get("handle") != handle or screen.get("truncated") is True
            or not isinstance(lines, list) or not all(isinstance(line, str) for line in lines)):
        return False
    sys.path.insert(0, str(REFRESH_SCRIPTS))
    try:
        from refresh_dialog import dialog_open
        from refresh_screen import input_state, screen_host

        return not dialog_open(lines) and screen_host(lines) == host and input_state(host, lines) == "empty"
    finally:
        sys.path.pop(0)


def empty_claude_composer(handle: str, screen: dict, *, require_idle: bool = False) -> bool:
    if not empty_agent_screen(handle, screen, "claude"):
        return False
    sys.path.insert(0, str(REFRESH_SCRIPTS))
    try:
        from refresh_composer_record import read_composer_record
        from refresh_core import read_marker

        marker = read_marker(handle)
        if marker is None:
            return False
        record = read_composer_record(handle, marker)
        if record is None or record["typed_length"] != 0:
            return False
        if not require_idle:
            return True
        from refresh_host_record import record_state

        return record_state("claude", marker.get("transcript_path")) == "idle"
    except (ImportError, OSError, ValueError, hook_runtime.HookTimeout):
        return False
    finally:
        sys.path.pop(0)


def wake_notice(handle: str, body: str) -> bool:
    notice = WAKE_NOTICE.fullmatch(body)
    return notice is not None and notice["handle"] == handle


def local_route(environment: str) -> bool:
    return environment == "local" or (
        not environment and not (os.environ.get("ORCA_ENVIRONMENT") or os.environ.get("ORCA_PAIRING_CODE")))


def wake_attempt_key(handle: str) -> str:
    return f"held-mail-wake:{handle}"


def denial(arguments: list[str], cwd: str, source_text: str, *, session_id: object = None) -> str | None:
    if arguments[:2] != ["terminal", "send"]:
        return None
    from boundary_shell import parse_options

    flags, positionals = parse_options(arguments[2:], SEND_VALUES)
    options = dict(flags)
    body = options.get("--text")
    if "--help" in options or "-h" in options or not body:
        return None
    if "--on" in options:
        return "Use --on with `orca orchestration send` for paired-server mail. Terminal lookups use --environment."
    if body.startswith(("$", "`", "/")) and ("$" in body or "`" in body):
        return None
    routing = [f"{flag}={options[flag]}" for flag in ("--terminal", "--environment", "--pairing-code") if flag in options]
    environment = routing_value(routing, "--environment")
    if "--environment" in options and not environment:
        return None
    target = terminal_send_target(routing)
    identity = target.get("agentIdentity")
    if not isinstance(identity, str) or not identity.strip():
        return None
    handle = target["handle"]
    local_claude = identity == "claude" and target.get("executionHostId") in (None, "local")
    if not HOST_COMMAND.fullmatch(body):
        reason = f"The Orca terminal runs an agent. Send messages with `orca orchestration send --to {shlex.quote(handle)}`."
        if (not local_claude or not wake_notice(handle, body) or options.get("--terminal") != handle
                or not WAKE_FLAGS <= options.keys() <= WAKE_FLAGS | WAKE_OPTIONAL_FLAGS or len(flags) != len(options)
                or positionals
                or "--enter" not in arguments[2:] or "--" in arguments[2:] or substitutions(source_text)):
            return reason
        if session_id and local_route(environment):
            from orca_status_hook import State

            if wake_attempt_key(handle) in State.load(session_id).fired:
                return f"A wake was already attempted for `{handle}`. Leave its draft and queued mail alone."
        try:
            from orca_held_mail import recipient_record

            if recipient_record(handle, "claude")[2]:
                return f"`{handle}` is watching its Orca inbox. Leave its terminal input untouched."
            screen = read_screen(handle, cwd, environment)
            if screen.get("draft") == body and empty_claude_composer(handle, screen, require_idle=True):
                return None
        except hook_runtime.HookTimeout:
            pass
        return reason

    screen = read_screen(handle, cwd, environment)
    draft = screen.get("draft")
    lines = screen.get("tail")
    retry = f"Resend the host command to `{handle}` after the dialog closes or the input line is empty."
    if isinstance(draft, str) and draft:
        if local_claude and empty_claude_composer(handle, screen):
            return f"Orca's draft disagrees with the empty composer in `{handle}`."
        return retry
    if isinstance(lines, list) and all(isinstance(line, str) for line in lines) and screen_occupied(lines):
        return retry
    return None


def main() -> int:
    raw = sys.stdin.read()
    command = command_of(raw)
    if not command or not all(word in command for word in ("orca", "terminal", "send")):
        return 0
    cwd = event_cwd(raw)
    session_id = json.loads(raw).get("session_id")
    for segment, _ in shell_targets(command):
        for text in texts_to_check(segment.text):
            try:
                segments = split_segments(text)
            except ValueError:
                continue
            for tokens in segments:
                if (arguments := orca_arguments(tokens)) and (reason := denial(
                    arguments, cwd, text, session_id=session_id,
                )):
                    deny(reason)
                    return 0
    return 0


if __name__ == "__main__":
    sys.exit(hook_runtime.run("orca_send_guard.py", main))
