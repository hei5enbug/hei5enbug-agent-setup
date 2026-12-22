"""PreToolUse checks that make a session reuse the Orca resources its task already has.

An `orca worktree create` whose `--name` matches an existing linked worktree of the same repository, by branch,
display name, or folder name, is denied with that worktree's id: the task reuses it, and separate work that needs
its own branch picks another name. An `orca terminal create` that starts no agent in a worktree where this session
already recorded a shell that is open, not kept for the user, and idle at an empty prompt is denied with that shell's
handle. A command routed to another host is not checked, and a failed read allows the command, so these checks
never block work on missing evidence.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path

REMOTE_OPTIONS = ("--host", "--environment", "--pairing-code", "--on")
DUPLICATE_REASON = (
    "Blocked: worktree `{name}` already exists for this repository (id:{id}). Reuse it, and its idle shell, for the "
    "same task. Choose another name only when separate work needs its own branch."
)
SHELL_REASON = (
    "Blocked: this session already has the idle shell `{handle}` in that worktree. Run the next command there with "
    "`orca terminal send --terminal {handle} --text '<command>' --enter` instead of opening another tab."
)


def option(arguments: list[str], name: str) -> str | None:
    import orca_cleanup_state

    return orca_cleanup_state.literal(orca_cleanup_state.last_value(arguments, name))


def same_name(row: dict, name: str) -> bool:
    branch = row.get("branch")
    short = branch.removeprefix("refs/heads/") if isinstance(branch, str) else None
    path = row.get("path")
    folder = Path(path).name if isinstance(path, str) and path else None
    return name in (short, row.get("displayName"), folder)


def duplicate_denial(arguments: list[str], cwd: str, read: Callable[..., dict | None],
                     common_dir: Callable[[str], str | None], repository_path: Callable[[str], str | None]) -> str | None:
    """Deny an `orca worktree create` whose name an existing linked worktree of the same repository already has."""
    name = option(arguments, "--name")
    selector = option(arguments, "--repo")
    base = repository_path(selector) if selector else cwd
    common = common_dir(base) if base else None
    if not name or common is None:
        return None
    rows = (read("worktree", "list", "--limit", "1000") or {}).get("result", {})
    rows = rows.get("worktrees") if isinstance(rows, dict) else None
    for row in rows if isinstance(rows, list) else []:
        if (isinstance(row, dict) and row.get("isMainWorktree") is False and same_name(row, name)
                and isinstance(row.get("path"), str) and os.path.isdir(row["path"])
                and common_dir(row["path"]) == common):
            return DUPLICATE_REASON.format(name=name, id=row.get("id"))
    return None


def session_shells(session_id: object, worktree_id: str) -> list[dict]:
    import orca_status_hook

    state = orca_status_hook.State.read(orca_status_hook.status_path(session_id))
    if state.path is None:
        return []
    return [row for row in state.terminals if row.get("worktreeId") == worktree_id and not row.get("keep")
            and row.get("sessionId") == state.path.stem and isinstance(row.get("handle"), str)]


def shell_denial(arguments: list[str], starts_agent: bool, session_id: object, read: Callable[..., dict | None]) -> str | None:
    """Deny a new shell tab in a worktree where this session's recorded shell is idle and still open."""
    import orca_terminal_cleanup

    import orca_cleanup_state

    selector = option(arguments, "--worktree")
    starts_agent = starts_agent or orca_cleanup_state.starts_agent(option(arguments, "--command"))
    if starts_agent or not selector or not selector.startswith("id:"):
        return None
    for row in session_shells(session_id, selector.removeprefix("id:")):
        if orca_terminal_cleanup.idle_shell(read, row["handle"], row.get("ptyId")):
            return SHELL_REASON.format(handle=row["handle"])
    return None


def session_of(raw: str) -> object:
    try:
        event = json.loads(raw)
    except ValueError:
        return None
    return event.get("session_id") if isinstance(event, dict) else None


def reuse_denial(pairs: list[tuple[list[str], bool]], raw: str, cwd: str, read: Callable[..., dict | None],
                 common_dir: Callable[[str], str | None], repository_path: Callable[[str], str | None]) -> str | None:
    """Check each Orca command of the segment list: (arguments, whether the segment starts an agent)."""
    import orca_cleanup_state

    try:
        for arguments, starts_agent in pairs:
            if orca_cleanup_state.has_option(arguments, *REMOTE_OPTIONS):
                continue
            if arguments[:2] == ["worktree", "create"]:
                reason = duplicate_denial(arguments, cwd, read, common_dir, repository_path)
            elif arguments[:2] == ["terminal", "create"]:
                reason = shell_denial(arguments, starts_agent, session_of(raw), read)
            else:
                reason = None
            if reason:
                return reason
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"orca_reuse_guard: allowed after a failed read: {error}", file=sys.stderr)
    return None
