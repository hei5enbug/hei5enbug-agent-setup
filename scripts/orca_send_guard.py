"""PreToolUse check for text sent to an Orca agent's terminal input."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import sys
from pathlib import Path

import hook_runtime
from orca_placement_hook import deny, event_cwd, orca_arguments, orca_result, routing_value, terminal_send_target
from orca_placement_hook import texts_to_check
from required_checks import shell_targets
from required_checks_hook import command_of, split_segments

REFRESH_SCRIPTS = Path(__file__).resolve().parents[1] / "skills" / "orca-plugin-refresh" / "scripts"
HOST_COMMAND = re.compile(r"/[A-Za-z0-9:-]+(?: [^\r\n]*)?")
SEND_VALUES = frozenset({"--terminal", "--environment", "--on", "--text", "--pairing-code"})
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


def empty_claude_composer(handle: str, screen: dict) -> bool:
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
        return record is not None and record["typed_length"] == 0
    except (ImportError, OSError, ValueError, hook_runtime.HookTimeout):
        return False
    finally:
        sys.path.pop(0)


def composer_evidence(handle: str, screen: dict) -> tuple[str, dict] | None:
    """The text an idle Claude Code composer shows and its current composer record, or None when either is missing,
    stale, or the screen is not that composer without a dialog."""
    lines = screen.get("tail")
    if (screen.get("source") != "screen" or screen.get("handle") != handle or screen.get("truncated") is True
            or not isinstance(lines, list) or not all(isinstance(line, str) for line in lines)):
        return None
    sys.path.insert(0, str(REFRESH_SCRIPTS))
    try:
        from refresh_composer_record import read_composer_record
        from refresh_core import read_marker
        from refresh_dialog import dialog_open
        from refresh_screen import claude_composer_text, screen_host

        if dialog_open(lines) or screen_host(lines) != "claude":
            return None
        shown = claude_composer_text(lines)
        marker = read_marker(handle)
        record = read_composer_record(handle, marker) if marker is not None else None
        return (shown, record) if shown is not None and record is not None else None
    except (ImportError, OSError, ValueError, hook_runtime.HookTimeout):
        return None
    finally:
        sys.path.pop(0)


def composer_input(handle: str, screen: dict) -> str:
    """Classify an idle Claude Code composer as `empty`, `suggestion` (only the dim suggestion the composer record names,
    with nothing typed), `text`, or `unknown` when the evidence is missing, stale, or inconsistent."""
    evidence = composer_evidence(handle, screen)
    if evidence is None:
        return "unknown"
    shown, record = evidence
    draft = screen.get("draft")
    if isinstance(draft, str) and draft and draft != shown:
        return "unknown"
    typed = record["typed_length"]
    if typed > 0:
        return "text"
    if record.get("typed_sha256") != hashlib.sha256(b"").hexdigest():
        return "unknown"
    if not shown and not draft:
        return "empty"
    suggestion = record.get("suggestion_sha256")
    return "suggestion" if suggestion == hashlib.sha256(shown.encode("utf-8")).hexdigest() else "unknown"


def suggestion_only(handle: str, screen: dict, cwd: str, environment: str) -> bool:
    """Two reads of the screen and the composer record both show only the recorded suggestion with nothing typed and
    the same record. A suggestion is never consent; the command itself must already be authorized."""
    first = composer_evidence(handle, screen)
    if first is None or composer_input(handle, screen) != "suggestion":
        return False
    again = read_screen(handle, cwd, environment)
    second = composer_evidence(handle, again)
    return (second is not None and composer_input(handle, again) == "suggestion" and second[0] == first[0]
            and second[1].get("written_at") == first[1].get("written_at"))


def wake_notice(handle: str, body: str) -> bool:
    notice = WAKE_NOTICE.fullmatch(body)
    return notice is not None and notice["handle"] == handle


def local_route(environment: str) -> bool:
    return environment == "local" or (
        not environment and not (os.environ.get("ORCA_ENVIRONMENT") or os.environ.get("ORCA_PAIRING_CODE")))


def denial(arguments: list[str], cwd: str) -> str | None:
    if arguments[:2] != ["terminal", "send"]:
        return None
    from boundary_shell import parse_options

    flags, _ = parse_options(arguments[2:], SEND_VALUES)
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
        return f"The Orca terminal runs an agent. Send messages with `orca orchestration send --to {shlex.quote(handle)}`."

    screen = read_screen(handle, cwd, environment)
    draft = screen.get("draft")
    lines = screen.get("tail")
    retry = f"Resend the host command to `{handle}` after the dialog closes or the input line is empty."
    if isinstance(draft, str) and draft:
        if local_claude and suggestion_only(handle, screen, cwd, environment):
            return None
        if local_claude and empty_claude_composer(handle, screen):
            return f"Orca's draft disagrees with the empty composer in `{handle}`."
        return retry
    if isinstance(lines, list) and all(isinstance(line, str) for line in lines) and screen_occupied(lines):
        if local_claude and suggestion_only(handle, screen, cwd, environment):
            return None
        return retry
    return None


def classify(arguments: list[str]) -> int:
    """Read-only: print how an idle local Claude Code composer reads now, for a caller that holds an authorized host
    command. It never types, accepts a suggestion, or clears input."""
    from boundary_shell import parse_options

    options = dict(parse_options(arguments, frozenset({"--terminal", "--environment"}))[0])
    handle, environment = options.get("--terminal"), options.get("--environment", "")
    if not handle:
        print("usage: orca_send_guard.py classify --terminal <handle> [--environment <name>]", file=sys.stderr)
        return 2
    screen = read_screen(handle, os.getcwd(), environment)
    verdict = composer_input(handle, screen) if local_route(environment) else "unknown"
    if verdict == "suggestion" and not suggestion_only(handle, screen, os.getcwd(), environment):
        verdict = "unknown"
    print(json.dumps({"terminal": handle, "input": verdict}))
    return 0


def main() -> int:
    if sys.argv[1:2] == ["classify"]:
        return classify(sys.argv[2:])
    raw = sys.stdin.read()
    command = command_of(raw)
    if not command or not all(word in command for word in ("orca", "terminal", "send")):
        return 0
    cwd = event_cwd(raw)
    for segment, _ in shell_targets(command):
        for text in texts_to_check(segment.text):
            try:
                segments = split_segments(text)
            except ValueError:
                continue
            for tokens in segments:
                if (arguments := orca_arguments(tokens)) and (reason := denial(arguments, cwd)):
                    deny(reason)
                    return 0
    return 0


if __name__ == "__main__":
    sys.exit(hook_runtime.run("orca_send_guard.py", main))
