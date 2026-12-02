"""PreToolUse check for text sent to an Orca agent's terminal input."""

from __future__ import annotations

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
SEND_VALUES = frozenset({"--terminal", "--environment", "--text", "--pairing-code"})


def screen_occupied(lines: list[str]) -> bool:
    sys.path.insert(0, str(REFRESH_SCRIPTS))
    try:
        from refresh_dialog import dialog_open
        from refresh_screen import input_state, screen_host
    finally:
        sys.path.pop(0)
    host = screen_host(lines)
    return dialog_open(lines) or (host is not None and input_state(host, lines) == "text")


def denial(arguments: list[str], cwd: str) -> str | None:
    if arguments[:2] != ["terminal", "send"]:
        return None
    from boundary_shell import parse_options

    flags, _ = parse_options(arguments[2:], SEND_VALUES)
    options = dict(flags)
    body = options.get("--text")
    if "--help" in options or "-h" in options or not body:
        return None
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
    if not HOST_COMMAND.fullmatch(body):
        return f"The Orca terminal runs an agent. Send messages with `orca orchestration send --to {shlex.quote(handle)}`."

    read_route = ["--environment", environment] if environment else []
    result = orca_result(cwd, "terminal", "read", "--terminal", handle, "--screen", *read_route) or {}
    screen = result.get("terminal")
    if not isinstance(screen, dict) or screen.get("source") == "screen-unavailable":
        return None
    draft = screen.get("draft")
    lines = screen.get("tail")
    if (isinstance(draft, str) and draft) or (
        isinstance(lines, list) and all(isinstance(line, str) for line in lines) and screen_occupied(lines)
    ):
        return f"Resend the host command to `{handle}` after the dialog closes or the input line is empty."
    return None


def main() -> int:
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
