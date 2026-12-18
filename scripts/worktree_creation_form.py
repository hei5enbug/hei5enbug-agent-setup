"""The one definition of a worktree creation the hooks can record.

The placement hook denies a creation in any other form before it runs, and the Orca status hook records a worktree only
from this form, so a worktree the cleanup should find is never created in a form it cannot see. A recordable creation
is one simple command with literal values: `git [-C <dir>] worktree add ...` or `orca worktree create ... --json`.
"""

from __future__ import annotations

import os
import re
import shlex
from pathlib import Path

from required_checks_hook import ASSIGNMENT, QUOTES, WRAPPERS, segments_of

ORCA_PROGRAMS = frozenset({"orca", "orca-dev", "orca-ide"})
WORKSPACE_VARIABLE = "HEI5ENBUG_WORKSPACE_FOR"
WORKSPACE_NEEDS = frozenset({"session", "user"})
GIT_SPECIAL = re.compile(r"[$`;&|<>\n\r*?\[\]{}~]")
ADD_SWITCHES = frozenset({
    "-f", "--force", "--checkout", "--no-checkout", "--lock", "-q", "--quiet", "--track", "--no-track",
    "--guess-remote", "--no-guess-remote", "--relative-paths", "--no-relative-paths",
})


def orca_arguments(tokens: list[str]) -> list[str] | None:
    """Return the arguments of an `orca` command line, or None when its program is not Orca."""
    index = 0
    while index < len(tokens) and (ASSIGNMENT.match(tokens[index]) or tokens[index] in WRAPPERS):
        index += 1
    if index >= len(tokens) or os.path.basename(tokens[index]) not in ORCA_PROGRAMS:
        return None
    return tokens[index + 1 :]


def workspace_need(tokens: list[str]) -> str | None:
    """Return `session` or `user` from a `HEI5ENBUG_WORKSPACE_FOR=<value>` prefix of a command, else None."""
    found = None
    for token in tokens:
        if ASSIGNMENT.match(token):
            name, _, value = token.partition("=")
            if name == WORKSPACE_VARIABLE and value in WORKSPACE_NEEDS:
                found = value
        elif token not in WRAPPERS:
            break
    return found


def is_worktree_create(arguments: list[str]) -> bool:
    return [token for token in arguments if not token.startswith("-")][:2] == ["worktree", "create"]


def runs_asynchronously(command: str) -> bool:
    """Whether the command holds an unquoted, unescaped `&`, which sends a command to the background or joins two."""
    quote = ""
    escaped = False
    for char in command:
        if escaped:
            escaped = False
        elif char == "\\" and quote != "'":
            escaped = True
        elif quote:
            quote = "" if char == quote else quote
        elif char in QUOTES:
            quote = char
        elif char == "&":
            return True
    return False


def standalone_orca_create(command: str) -> list[str] | None:
    """Return the arguments of `command` when it is one literal `orca worktree create ... --json`, else None.

    A command that runs in the background is never standalone, because the recorder needs its response and creation window.
    """
    if runs_asynchronously(command):
        return None
    segments = segments_of(command)
    if len(segments) != 1 or any("$" in token or "`" in token for token in segments[0]):
        return None
    arguments = orca_arguments(segments[0])
    if arguments is None or not is_worktree_create(arguments) or "--json" not in arguments:
        return None
    return arguments


def add_values(values: list[str]) -> tuple[list[str], str | None, bool] | None:
    """Split the arguments after `git worktree add` into positionals, the new branch, and whether HEAD is detached."""
    positional: list[str] = []
    branch: str | None = None
    detached = False
    index = 0
    while index < len(values):
        value = values[index]
        if value in ("-b", "-B"):
            if index + 1 == len(values):
                return None
            branch, index = values[index + 1], index + 1
        elif value[:2] in ("-b", "-B") and len(value) > 2 and not value.startswith("--"):
            branch = value[2:]
        elif value in ("-d", "--detach"):
            detached = True
        elif value == "--reason":
            index += 1
        elif value == "--":
            positional.extend(values[index + 1 :])
            break
        elif value.startswith("--reason=") or value in ADD_SWITCHES:
            pass
        elif value.startswith("-"):
            return None
        else:
            positional.append(value)
        index += 1
    if branch is not None and (detached or branch.startswith("-") or not branch.strip()):
        return None
    return positional, branch, detached


def git_worktree_add(command: str, cwd: str) -> dict | None:
    """Return `{cwd, path, branch}` for a literal single `git [-C <dir>] worktree add ...`, else None.

    `branch` is the branch the command would create, or None for a detached worktree or one that names a commit. It is
    the proof the recorder checks against the repository before and after the command ran.
    """
    if not command or GIT_SPECIAL.search(command):
        return None
    try:
        git, *args = shlex.split(command)
    except ValueError:
        return None
    if git != "git":
        return None
    if len(args) >= 2 and args[0] == "-C":
        cwd = os.path.join(cwd, args[1])
        args = args[2:]
    if args[:2] != ["worktree", "add"] or any(value in ("-h", "--help") for value in args):
        return None
    parsed = add_values(args[2:])
    if parsed is None or len(parsed[0]) not in (1, 2):
        return None
    positional, branch, detached = parsed
    if branch is None and not detached and len(positional) == 1:
        branch = Path(positional[0]).name
    if branch is not None and not branch.strip():
        return None
    return {"cwd": os.path.realpath(cwd), "path": os.path.join(cwd, positional[0]), "branch": branch}
