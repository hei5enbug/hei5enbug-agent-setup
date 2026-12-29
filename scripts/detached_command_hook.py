"""Send a command that is detached to outlive the session to its own Orca or Herdr terminal, where its end can be read."""

from __future__ import annotations

import json
import os
import re
import sys
from itertools import dropwhile
from pathlib import Path

DETACHING_PROGRAMS = frozenset({"nohup", "setsid", "disown"})
DETACHING_PYTHON = re.compile(r"start_new_session\s*=\s*True|\bos\.setsid\(")
WRAPPERS = frozenset({"env", "command", "time", "exec"})
ASSIGNMENT = re.compile(r"\w+=")
PYTHON = re.compile(r"python(?:\d+(?:\.\d+)*)?")
START = {
    "herdr": "`hc run --bg --outlive-parent --name <name> <command>`",
    "orca": "a standalone `orca terminal create --title \"<name>\" --command '<command>; echo \"exit code: $?\"' --json`",
}


def names_detaching(raw: str) -> bool:
    return bool(os.environ.get("HC_TERMINAL_ID") or os.environ.get("ORCA_TERMINAL_HANDLE")) and (
        any(name in raw for name in DETACHING_PROGRAMS) or DETACHING_PYTHON.search(raw) is not None)


def detaches(command: str) -> bool:
    from required_checks_hook import segments_of

    for segment in segments_of(command):
        words = list(dropwhile(lambda word: word in WRAPPERS or ASSIGNMENT.match(word), segment))
        program = os.path.basename(words[0]) if words else ""
        if program in DETACHING_PROGRAMS:
            return True
        inline = words[1:2] == ["-"] or any(word.startswith("-") and not word.startswith("--") and "c" in word for word in words[1:3])
        if PYTHON.fullmatch(program) and inline and DETACHING_PYTHON.search(command):
            return True
    return False


def main() -> int:
    event = json.load(sys.stdin)
    tool_input = event.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str) or not detaches(command):
        return 0
    import session_app

    app = session_app.current()
    if app not in START:
        return 0
    rules = Path(__file__).resolve().parents[1] / "instructions" / "terminal-commands.md"
    print(f"Blocked: a detached command reports no end, and nobody closes it. Run a command that must outlive the session in its own "
          f"terminal with {START[app]}. Before that, read {rules.as_posix()}.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
