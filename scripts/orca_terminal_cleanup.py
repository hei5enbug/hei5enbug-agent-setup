"""Identify never-used shell terminals and close them in the session's own worktree.

A never-used shell terminal runs no agent, shows only a shell prompt with an empty input line, and holds no command in
its output.
"""

from __future__ import annotations

import os
import re
import time
from collections.abc import Callable

PROMPT_ENDINGS = ("%", "$", "#", ">", "❯")
POWERLINE_SEPARATOR = re.compile(r"[\ue0a0-\ue0d7]")
RIGHT_PROMPT_GAP = re.compile(r"\S(?:\s{2,}|\t)\S")
BANNER = "Last login"
BUDGET_SECONDS = 4.0

Run = Callable[..., "dict | None"]


def is_bare_prompt(line: str) -> bool:
    """True for a line that is a shell prompt with nothing typed after it."""
    text = line.rstrip()
    before = text[:-1]
    if any(ending in before for ending in PROMPT_ENDINGS):
        return False
    if POWERLINE_SEPARATOR.search(text):
        return POWERLINE_SEPARATOR.fullmatch(text[-1]) is not None and not RIGHT_PROMPT_GAP.search(text)
    return text.endswith(PROMPT_ENDINGS) and (
        not before or before[-1].isspace() or text.endswith("❯")
    )


def lines_of(tail: object) -> list[str] | None:
    """The lines of a terminal read, which Orca may give as a list or as one text, or None for anything else."""
    if isinstance(tail, str):
        return tail.splitlines()
    return tail if isinstance(tail, list) and all(isinstance(line, str) for line in tail) else None


def only_prompts(tail: object) -> bool:
    """True when the non-blank lines of `tail` are all bare prompts, apart from a shell's login banner, and one exists."""
    lines = lines_of(tail)
    if lines is None:
        return False
    shown = [line for line in lines if line.strip() and not line.lstrip().startswith(BANNER)]
    return bool(shown) and all(is_bare_prompt(line) for line in shown)


def read_terminal(run: Run, handle: str, screen: bool) -> dict | None:
    arguments = ["terminal", "read", "--terminal", handle, *(["--screen"] if screen else [])]
    payload = run(*arguments)
    try:
        terminal = payload["result"]["terminal"]
    except (KeyError, TypeError):
        return None
    if not isinstance(terminal, dict) or terminal.get("status") != "running":
        return None
    if terminal.get("draft") or terminal.get("agentIdentity") or terminal.get("process"):
        return None
    if screen and terminal.get("source") != "screen":
        return None
    return terminal


def never_used(run: Run, handle: str, pty_id: str | None = None) -> bool:
    """Read the output, then the screen last, so typing that began in between still shows; judge both."""
    stream = read_terminal(run, handle, screen=False)
    if stream is None or stream.get("truncated") is not False or stream.get("limited"):
        return False
    if not only_prompts(stream.get("tail")):
        return False
    screen = read_terminal(run, handle, screen=True)
    if pty_id is not None and (
        screen is None or screen.get("handle") != handle or screen.get("ptyId", pty_id) != pty_id
    ):
        return False
    lines = screen_lines(screen)
    return len(lines) == 1 and only_prompts(lines)


def screen_lines(screen: dict | None) -> list[str]:
    lines = lines_of(screen.get("tail")) if screen is not None else None
    return [line for line in lines or () if line.strip()]


def last_screen_line(lines: list[str], rows: object) -> str | None:
    """Return the last nonblank logical line, or None when wrapped rows cannot be joined."""
    end = next((index for index in reversed(range(len(lines))) if lines[index].strip()), None)
    if end is None:
        return ""
    if rows is None:
        return lines[end]
    if not isinstance(rows, list) or len(rows) != len(lines) or not all(isinstance(row, dict) for row in rows):
        return None
    parts = [lines[end]]
    while rows[end].get("wrapped") is True:
        if end == 0:
            return None
        end -= 1
        spaces = rows[end].get("trailingSpaces", 0)
        if type(spaces) is not int or spaces < 0:
            return None
        parts.extend((" " * spaces, lines[end]))
    return "".join(reversed(parts))


def owner_host(host: object, environment: object = None) -> str | None:
    """The host that owns a worktree: the one recorded, `local` when nothing routes elsewhere, else None."""
    if isinstance(host, str) and host.strip():
        return host
    return None if environment else "local"


def terminal_list(run: Run, worktree: str, host: str | None = None) -> tuple[list[dict] | None, str | None]:
    """Return a worktree's terminal list and None, or None and the check that made the list unreadable.

    The list is complete when the host that owns the worktree is not among `hostScope.omittedHostIds`, whichever other
    hosts Orca left out. With no owner host, any omitted host makes the list unreadable.
    """
    payload = run("terminal", "list", "--worktree", f"id:{worktree}")
    result = payload.get("result") if payload else None
    if not isinstance(result, dict):
        return None, "Orca did not return the worktree's terminal list"
    if result.get("truncated"):
        return None, "Orca truncated the worktree's terminal list"
    scope = result.get("hostScope")
    omitted = scope.get("omittedHostIds") if isinstance(scope, dict) else None
    if omitted:
        names = [item for item in omitted if isinstance(item, str)] if isinstance(omitted, list) else []
        if host is None:
            return None, f"Orca's terminal list omits {', '.join(names) or 'a host'} and the worktree's host is unknown"
        if host in names or not isinstance(omitted, list):
            return None, f"Orca's terminal list omits {host}, the host that owns the worktree"
    rows = result.get("terminals")
    if (not isinstance(rows, list) or result.get("totalCount", len(rows)) != len(rows)
            or any(not isinstance(row, dict) or not isinstance(row.get("handle"), str)
                   or row.get("worktreeId", worktree) != worktree for row in rows)):
        return None, "Orca's terminal list for the worktree is incomplete or malformed"
    return rows, None


def worktree_terminals(run: Run, worktree: str, host: str | None = None) -> list[dict] | None:
    return terminal_list(run, worktree, host)[0]


def owned_shell(row: dict, record: dict) -> bool:
    if row.get("handle") == os.environ.get("ORCA_TERMINAL_HANDLE") or any(
        row.get(key) for key in ("agentIdentity", "process", "draft")
    ):
        return False
    if row.get("connected") is False or row.get("writable") is False:
        return False
    return all(row.get(key) == record[key] for key in ("handle", "ptyId", "worktreeId")) and (
        not record.get("executionHostId") or row.get("executionHostId") == record["executionHostId"]
    )


def idle_shell(run: Run, handle: str, pty_id: str) -> bool:
    screen = read_terminal(run, handle, screen=True)
    if (screen is None or screen.get("handle") != handle or screen.get("ptyId", pty_id) != pty_id
            or screen.get("limited") or screen.get("truncated")):
        return False
    lines = lines_of(screen.get("tail"))
    prompt = last_screen_line(lines, screen.get("tailRows")) if lines is not None else None
    return prompt is not None and is_bare_prompt(prompt)


def sibling_terminals(run: Run, own_handle: str) -> list[dict]:
    payload = run("terminal", "list")
    try:
        terminals = payload["result"]["terminals"]
    except (KeyError, TypeError):
        return []
    if not isinstance(terminals, list):
        return []
    terminals = [item for item in terminals if isinstance(item, dict) and isinstance(item.get("handle"), str)]
    own = next((item for item in terminals if item["handle"] == own_handle), None)
    if own is None or not isinstance(own.get("worktreeId"), str):
        return []
    host = own.get("executionHostId")
    if not isinstance(host, str) or not host.strip() or host == "runtime:unresolved-owner":
        return []
    return [item for item in terminals if item.get("worktreeId") == own["worktreeId"]
            and item.get("executionHostId") == host]


def close_unused(run: Run, own_handle: str, budget: float = BUDGET_SECONDS) -> list[str]:
    """Close never-used shell terminals beside the current session within the shared command budget."""
    deadline = time.monotonic() + budget

    def run_within_budget(*arguments: str) -> dict | None:
        remaining = deadline - time.monotonic()
        return run(*arguments, timeout=remaining) if remaining > 0 else None

    closed: list[str] = []
    for terminal in sibling_terminals(run_within_budget, own_handle):
        handle = terminal["handle"]
        if handle == own_handle or terminal.get("agentIdentity") or terminal.get("process"):
            continue
        if never_used(run_within_budget, handle) and run_within_budget("terminal", "close", "--terminal", handle):
            closed.append(handle)
    return closed
