"""Where a command that Herdr runs works, which shell line it is, and what an `hc file` call touches."""

from __future__ import annotations

import os

import herdr_command
from approval_state import Outcome
from guard_shell import strip_prefix


def place(words, cwd):
    """The folder an `hc` call runs its command in: its own `--cwd`, or a folder that does not exist here when the command
    runs on another machine, so nothing on this machine vouches for it. None when the words make no such call."""
    program, _ = strip_prefix(words, herdr=False)
    if not program or os.path.basename(program[0]) not in herdr_command.PROGRAMS:
        return None
    elsewhere, folder = herdr_command.runs_elsewhere(program)
    if elsewhere:
        return os.path.join(os.sep, "herdr-machine", (folder or "home").lstrip("/~"))
    return os.path.abspath(os.path.join(cwd, os.path.expanduser(folder))) if folder else None


def line(words):
    """The shell line that an `hc run` or `hc exec` segment runs, or None for any other segment."""
    program, _ = strip_prefix(words, herdr=False)
    return herdr_command.shell_line(program) if program else None


def context(words, cwd):
    """The folder and the shell line of a Herdr call, and the folder that the segment's command runs in."""
    folder = place(words, cwd)
    return folder, line(words), folder or cwd


def raw_tail(raw, words, stripped):
    """The unexpanded arguments of the command that is left without its wrappers, or None when they do not line up."""
    if raw is None or len(raw) != len(words) or len(words) < len(stripped) or words[-1:] != stripped[-1:]:
        return None
    return raw[len(words) - len(stripped) + 1:]


def file_outcome(words, cwd):
    """An `hc` or `herdr-app` call that runs no command: a file read or write by its path, else a pass."""
    call = herdr_command.parse(words)
    if call.action != "file" or len(call.operands) < 2:
        return Outcome("pass", [], [])
    from guard_tools import classify_file_tool

    tool = {"read": "Read", "write": "Write", "edit": "Edit"}.get(call.operands[0])
    if tool is None:
        return Outcome("pass", [], [])
    base = os.path.expanduser(call.folder or ("~" if call.machine else cwd))
    return classify_file_tool(tool, {"file_path": os.path.join(cwd, base, os.path.expanduser(call.operands[1]))}, cwd)
