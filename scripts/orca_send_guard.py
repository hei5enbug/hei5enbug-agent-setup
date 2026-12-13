"""PreToolUse checks for Orca terminal input and experimental handoff briefs."""

from __future__ import annotations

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
SEND_VALUES = frozenset({"--terminal", "--environment", "--text", "--pairing-code"})
MAIL_VALUES = frozenset({
    "--type", "--to", "--from", "--subject", "--body", "--body-file", "--environment", "--on",
    "--on-client", "--item", "--chat", "--for", "--delivery", "--file",
})
HANDOFF_FIELD = re.compile(r"^[ \t]*Decisions:[ \t]*(?:\S|\r?\n[ \t]*[-*>][ \t]+\S)", re.MULTILINE)
HANDOFF_HEREDOC = re.compile(r"""[ \t]+<<(-?)[ \t]*(['"])([A-Za-z_]\w*)\2[ \t]*$""")
HANDOFF_BODY_LIMIT = 65_536
WAKE_FLAGS = {"--terminal", "--text", "--enter"}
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


def empty_claude_composer(handle: str, screen: dict, *, require_idle: bool = False) -> bool:
    lines = screen.get("tail")
    if (screen.get("source") != "screen" or screen.get("handle") != handle
            or not isinstance(lines, list) or not all(isinstance(line, str) for line in lines)):
        return False
    sys.path.insert(0, str(REFRESH_SCRIPTS))
    try:
        from refresh_composer_record import read_composer_record
        from refresh_core import read_marker
        from refresh_dialog import dialog_open
        from refresh_screen import input_state, screen_host

        if dialog_open(lines) or screen_host(lines) != "claude" or input_state("claude", lines) != "empty":
            return False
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


def denial(arguments: list[str], cwd: str, source_text: str) -> str | None:
    if arguments[:2] != ["terminal", "send"]:
        return None
    from boundary_shell import parse_options

    flags, positionals = parse_options(arguments[2:], SEND_VALUES)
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
    local_claude = identity == "claude" and target.get("executionHostId") in (None, "local")
    if not HOST_COMMAND.fullmatch(body):
        reason = f"The Orca terminal runs an agent. Send messages with `orca orchestration send --to {shlex.quote(handle)}`."
        notice = WAKE_NOTICE.fullmatch(body) if local_claude else None
        if (notice is None or notice["handle"] != handle or options.get("--terminal") != handle
                or options.keys() != WAKE_FLAGS or len(flags) != len(WAKE_FLAGS) or positionals
                or "--enter" not in arguments[2:] or "--" in arguments[2:] or substitutions(source_text)):
            return reason
        try:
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


def handoff_stdin(segment: str) -> str:
    header, _, content = segment.partition("\n")
    match = HANDOFF_HEREDOC.search(header)
    if not match or len(split_segments(header)) != 2:
        return ""
    strip_tabs, _, delimiter = match.groups()
    rows = content.splitlines()
    if strip_tabs:
        rows = [row.lstrip("\t") for row in rows]
    if not rows or rows[-1] != delimiter:
        return ""
    return "\n".join(rows[:-1])


def handoff_denial(arguments: list[str], cwd: str, literal_call: bool, stdin: str = "") -> str | None:
    if arguments[:2] != ["orchestration", "send"]:
        return None
    from boundary_shell import parse_options

    flags, _ = parse_options(arguments[2:], MAIL_VALUES)
    options = dict(flags)
    if options.get("--type") != "handoff" or options.keys() & {"--help", "-h"}:
        return None
    inline = options.get("--body") or ""
    path = options.get("--body-file")
    body = inline if literal_call and path is None and "$" not in inline else ""
    if literal_call and not inline and path == "-":
        body = stdin
    if literal_call and not inline and path and path != "-" and not any(char in path for char in "$`~*?[{"):
        file = Path(cwd) / path
        try:
            if file.is_file() and file.stat().st_size <= HANDOFF_BODY_LIMIT:
                with file.open(encoding="utf-8") as source:
                    body = source.read(HANDOFF_BODY_LIMIT)
        except (OSError, UnicodeError):
            pass
    if len(body.encode("utf-8")) <= HANDOFF_BODY_LIMIT and HANDOFF_FIELD.search(body):
        return None
    return ("Send the Orca handoff separately with a quoted heredoc, literal --body, or local --body-file. "
            "Include a Decisions: field quoting applicable decisions with their sources, or write Decisions: none.")


def main() -> int:
    raw = sys.stdin.read()
    command = command_of(raw)
    if not command or "orca" not in command or "send" not in command:
        return 0
    terminal_send = "terminal" in command
    handoff = "handoff" in command and os.environ.get("HEI5ENBUG_EXPERIMENT_HANDOFF_DECISIONS") == "1"
    if not terminal_send and not handoff:
        return 0
    cwd = event_cwd(raw)
    command_segments = list(shell_targets(command)) if handoff else shell_targets(command)
    for segment, _ in command_segments:
        for text in texts_to_check(segment.text):
            try:
                segments = split_segments(text)
            except ValueError:
                continue
            for tokens in segments:
                if not (arguments := orca_arguments(tokens)):
                    continue
                reason = denial(arguments, cwd, text) if terminal_send else None
                if handoff and reason is None:
                    stdin = handoff_stdin(segment.text)
                    literal = len(command_segments) == 1 and not substitutions(text) and (len(segments) == 1 or stdin)
                    reason = handoff_denial(arguments, cwd, bool(literal), stdin)
                if reason:
                    deny(reason)
                    return 0
    return 0


if __name__ == "__main__":
    sys.exit(hook_runtime.run("orca_send_guard.py", main))
