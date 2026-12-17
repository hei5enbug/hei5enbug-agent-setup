from __future__ import annotations

import fnmatch
import json
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

import orca_terminal_cleanup as terminal_cleanup  # noqa: E402

import session_overview as overview  # noqa: E402
from shell_processes import pane_keys, Processes  # noqa: E402

LOCAL = "local"
IDENTITY = ("handle", "ptyId", "incarnationId")
RECORD_IDENTITY = ("handle", "ptyId", "worktreeId", "executionHostId")
CREATE_WINDOW_MS = 2000
SCREEN_LINES = 5


def local_read(runner, command, *args):
    try:
        return overview.read_result(runner, command, [*args, "--environment", LOCAL])
    except overview.OverviewError:
        return None


def record_key(row):
    return tuple(row.get(field) for field in RECORD_IDENTITY)


def records(env):
    home = Path(env["HOME"]) if env.get("HOME") else Path.home()
    root = Path(env.get("XDG_STATE_HOME") or home / ".local/state")
    folder = root / "hei5enbug-agent-setup" / "orca-status"
    found = {}
    try:
        paths = list(folder.iterdir())
    except FileNotFoundError:
        return {}
    except OSError:
        return None
    try:
        for path in paths:
            if path.suffix != ".json" or path.name.endswith(".cleanup.json"):
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
            for row in data.get("terminals", []):
                key = record_key(row)
                if all(isinstance(value, str) and value for value in key) and row.get("sessionId") == path.stem:
                    found[key] = row
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    return found


def read_terminal(runner, command, handle, *, screen):
    result = local_read(runner, command, "terminal", "read", "--terminal", handle, *(["--screen"] if screen else []))
    row = (result or {}).get("terminal")
    return row if isinstance(row, dict) and row.get("handle") == handle else {}


def current_screen(runner, command, handle, expected=None):
    data = read_terminal(runner, command, handle, screen=True)
    lines = terminal_cleanup.lines_of(data.get("tail")) if data.get("source") == "screen" else None
    if expected and any(data.get(key, value) != value for key, value in zip(IDENTITY, expected)):
        return data, lines, "identity_changed"
    if lines is None or data.get("status") != "running" or data.get("limited") is not False:
        return data, lines, "screen_unreadable"
    if data.get("draft") not in (None, ""):
        return data, lines, "screen_not_idle"
    return data, lines, None


def screen_check(runner, command, handle, expected=None):
    data, lines, failed = current_screen(runner, command, handle, expected)
    if failed:
        return lines, failed
    if data.get("agentIdentity"):
        return lines, "agent_running"
    if data.get("process"):
        return lines, "process_running"
    prompt = terminal_cleanup.last_screen_line(lines, data.get("tailRows"))
    if prompt is None:
        return lines, "screen_unreadable"
    if not terminal_cleanup.is_bare_prompt(prompt):
        return lines, "screen_not_idle"
    return lines, None


def untouched(runner, command, row, worktree, owner, lines, failed):
    lineage = worktree.get("lineage")
    created = lineage.get("createdAt") if isinstance(lineage, dict) else None
    last = row.get("lastOutputAt")
    if type(created) not in (int, float) or type(last) not in (int, float) or last < created:
        return None
    if not owner.get("first") and last > created + CREATE_WINDOW_MS:
        return None
    if failed:
        return None if failed == "screen_unreadable" else False
    stream = read_terminal(runner, command, row["handle"], screen=False)
    if (stream.get("status") != "running" or stream.get("truncated") is not False
            or stream.get("limited") is not False):
        return None
    stream_lines = terminal_cleanup.lines_of(stream.get("tail"))
    if stream_lines is None:
        return None
    return len([line for line in lines if line.strip()]) == 1 and terminal_cleanup.only_prompts(stream_lines)


def worktree_can_close(runner, command, worktree_id, path, roots, cwds):
    from cleanup_checks import PASS, status_checks
    from orca_cleanup_run import REGENERABLE

    if not isinstance(path, str) or cwds is None:
        return False
    base = os.path.realpath(path)
    for pid, cwd in cwds:
        resolved = os.path.realpath(cwd)
        if pid not in roots and (resolved == base or resolved.startswith(base + os.sep)):
            return False
    status, ignored = status_checks(runner, path)
    if status["status"] != PASS or any(
        not any(fnmatch.fnmatchcase(os.path.basename(item.strip('"').rstrip("/")), pattern) for pattern in REGENERABLE)
        for item in ignored
    ):
        return False
    code, count, _ = runner(["git", "--literal-pathspecs", "-C", path, "rev-list", "--count", "@{upstream}..HEAD"])
    if code or count.strip() != "0":
        return False
    result = local_read(runner, command, "ports", "--worktree", f"id:{worktree_id}")
    return (result or {}).get("ports") == []


def shell_rows(runner, command, now, env, terminals, memory, worktrees, listed, idle_worktrees, lists_complete):
    from cleanup_checks import lsof_processes

    terminals = [t for t in terminals if isinstance(t, dict) and t.get("executionHostId") == LOCAL
                 and isinstance(t.get("handle"), str)]
    if not terminals:
        return [], set()
    worktree_data = {wt.get("id"): wt for wt in listed if local_worktree(wt)}
    ps_rows = {wt.get("worktreeId"): wt for wt in worktrees if local_worktree(wt)}
    agent_panes = {a.get("paneKey") for wt in ps_rows.values() for a in wt.get("agents") or [] if isinstance(a, dict)}
    agent_worktrees = {wt_id for wt_id, wt in ps_rows.items() if wt.get("agents")}
    unknown_terminals = []
    for terminal in terminals:
        if terminal.get("agentIdentity") or pane_keys(terminal) & agent_panes:
            agent_worktrees.add(terminal.get("worktreeId"))
        else:
            unknown_terminals.append(terminal)
    if not unknown_terminals:
        return [], agent_worktrees

    processes = Processes(runner, memory)
    directory_rows = lsof_processes(runner) if processes.table and (processes.panes or processes.ptys) else None
    directories = dict(directory_rows or [])
    registered = records(env)
    live_ids, complete_ids = processes.session_ids(list(ps_rows.values()))
    unknown_worktrees = set()
    rows = []
    ready = {}
    for terminal in unknown_terminals:
        handle, wt_id = terminal["handle"], terminal.get("worktreeId")
        root, attached = processes.attached(terminal)
        process_check = processes.check(root, attached)
        if process_check == "agent_running":
            agent_worktrees.add(wt_id)
            continue
        if root is None:
            unknown_worktrees.add(wt_id)
        wt = {**ps_rows.get(wt_id, {}), **worktree_data.get(wt_id, {})}
        lines, failed = screen_check(runner, command, handle)
        if failed == "agent_running":
            agent_worktrees.add(wt_id)
            continue
        main, orphaned = wt.get("isMainWorktree"), terminal.get("orphaned")
        key = record_key(terminal)
        ownership_readable = registered is not None and all(isinstance(value, str) and value for value in key)
        owner = registered.get(key, {}) if ownership_readable else {}
        session_id = owner.get("sessionId")
        ended = (False if session_id in live_ids else True if complete_ids else None) if session_id else None
        if failed is None and process_check is None and terminal_check(terminal, handle, env) is None:
            if all(isinstance(terminal.get(key), str) and terminal[key] for key in IDENTITY):
                ready[handle] = root
        rows.append({
            "handle": handle, "pty_id": terminal.get("ptyId"), "incarnation_id": terminal.get("incarnationId"),
            "worktree_id": wt_id, "worktree_path": wt.get("path") or terminal.get("worktreePath") or None,
            "worktree_name": wt.get("displayName"), "is_main_worktree": main if isinstance(main, bool) else None,
            "cwd": directories.get(root), "idle_minutes": overview.minutes_since(terminal.get("lastOutputAt"), now),
            "screen_lines": None if lines is None else lines[-SCREEN_LINES:],
            "created_by_session": bool(owner) if ownership_readable else None, "creating_session_ended": ended,
            "untouched_since_create": untouched(runner, command, terminal, wt, owner, lines, failed),
            "orphaned": orphaned if isinstance(orphaned, bool) else None,
        })

    for row in rows:
        wt_id = row["worktree_id"]
        elsewhere = True if wt_id in agent_worktrees else (
            False if lists_complete and wt_id in ps_rows and wt_id not in unknown_worktrees else None
        )
        row["agent_elsewhere_in_worktree"] = elsewhere
        row["preselected"] = bool(
            row["handle"] in ready and row["is_main_worktree"] is False and elsewhere is False
            and (row["creating_session_ended"] or row["untouched_since_create"] or row["orphaned"])
        )

    grouped = set()
    if lists_complete:
        by_handle = {row["handle"]: row for row in rows}
        for wt in idle_worktrees:
            wt_id, handles = wt["worktree_id"], wt["terminal_handles"]
            if (wt_id in agent_worktrees or wt.get("child_count") != 0 or not handles
                    or not set(handles) <= ready.keys()
                    or any(by_handle[h]["is_main_worktree"] is not False for h in handles)):
                continue
            if worktree_can_close(runner, command, wt_id, wt.get("path"), {ready[h] for h in handles}, directory_rows):
                wt["shells"] = [by_handle[h] for h in handles]
                grouped.update(handles)
    return [row for row in rows if row["handle"] not in grouped], agent_worktrees


def local_worktree(row):
    return isinstance(row, dict) and row.get("executionHostId") in (None, LOCAL)


def shown_terminal(runner, command, handle):
    result = local_read(runner, command, "terminal", "show", "--terminal", handle)
    row = (result or {}).get("terminal")
    return row if isinstance(row, dict) else None


def terminal_check(row, handle, env, expected=None, *, exiting=None):
    if handle == env.get("ORCA_TERMINAL_HANDLE"):
        return "current_terminal"
    if row is None:
        return "terminal_unreadable"
    if row.get("executionHostId") != LOCAL:
        return "execution_host"
    if row.get("handle") != handle or (expected is not None and tuple(row.get(k) for k in IDENTITY) != expected):
        return "identity_changed"
    if exiting and row.get("agentIdentity") != exiting:
        return "agent_unverified"
    if not exiting and row.get("agentIdentity"):
        return "agent_running"
    if row.get("process"):
        return "process_running"
    if row.get("draft") not in (None, ""):
        return "screen_not_idle"
    if row.get("connected") is not True or row.get("writable") is not True:
        return "terminal_unreadable"
    return None


def listed_terminals(runner, command):
    result = local_read(runner, command, "terminal", "list")
    if result is None:
        return None
    result = overview.expand_terminal_list(result, lambda args: local_read(runner, command, *args))
    if not overview.complete_list(result, "terminals") or result.get("limited"):
        return None
    rows = result["terminals"]
    if any(not isinstance(row, dict) or not isinstance(row.get("handle"), str) or not row["handle"].strip()
           for row in rows) or len({row["handle"] for row in rows}) != len(rows):
        return None
    return rows


def single_pane(rows, row):
    if rows is None or any(not isinstance(t.get("tabId"), str) or not t["tabId"] for t in rows):
        return "terminal_unreadable"
    if not row.get("tabId") or not row.get("leafId"):
        return "terminal_unreadable"
    matching = [t for t in rows if t["handle"] == row["handle"]]
    if len(matching) != 1 or any(matching[0].get(k) != row.get(k) for k in (*IDENTITY, "tabId", "leafId")):
        return "identity_changed"
    if (sum(t["tabId"] == row["tabId"] for t in rows) != 1
            or any(t.get("paneCount", 1) != 1 for t in (row, matching[0]))):
        return "multiple_panes"
    return None


def close_approved(runner, command, approved, env, *, original_pane=None):
    results = {}
    for expected in approved:
        handle = expected[0]
        if handle in results:
            continue
        row = None if handle == env.get("ORCA_TERMINAL_HANDLE") else shown_terminal(runner, command, handle)
        failed = terminal_check(row, handle, env, tuple(expected))
        if failed is None:
            memory = local_read(runner, command, "diagnostics", "memory")
            _, failed = screen_check(runner, command, handle, expected)
        if failed is None:
            row = shown_terminal(runner, command, handle)
            failed = terminal_check(row, handle, env, tuple(expected))
        if failed is None and original_pane is not None and original_pane != pane_keys(row):
            failed = "identity_changed"
        if failed is None:
            failed = single_pane(listed_terminals(runner, command), row)
        if failed is None:
            processes = Processes(runner, memory)
            failed = processes.check(*processes.attached(row))
        if failed:
            results[handle] = {"status": "skipped", "failed_check": failed}
        elif local_read(runner, command, "terminal", "close", "--terminal", handle) is None:
            results[handle] = {"status": "failed", "failed_check": "close_failed"}
        else:
            remaining = listed_terminals(runner, command)
            if remaining is None:
                results[handle] = {"status": "unverified", "failed_check": "terminal_list_unreadable"}
            elif any(t["handle"] == handle or t.get("tabId") == row["tabId"]
                     or t.get("ptyId") == expected[1] for t in remaining):
                results[handle] = {"status": "unverified", "failed_check": "terminal_still_listed"}
            else:
                results[handle] = {"status": "closed"}
    return results


def recommendation(runner, command, kept_shells, kept_worktrees, env):
    from cleanup_checks import lsof_processes

    if not kept_shells and not kept_worktrees:
        return None
    listed = local_read(runner, command, "terminal", "list")
    if listed is not None:
        listed = overview.expand_terminal_list(listed, lambda args: local_read(runner, command, *args))
    if listed is None or not overview.complete_list(listed, "terminals"):
        return None
    processes = Processes(runner, local_read(runner, command, "diagnostics", "memory"))
    by_worktree = {}
    idle = {}
    count = 0
    for row in listed["terminals"]:
        if not isinstance(row, dict) or not isinstance(row.get("handle"), str):
            continue
        handle, wt_id = row["handle"], row.get("worktreeId")
        by_worktree.setdefault(wt_id, set()).add(handle)
        if (handle not in kept_shells and wt_id not in kept_worktrees) or terminal_check(row, handle, env):
            continue
        root, attached = processes.attached(row)
        if processes.check(root, attached) is not None or screen_check(runner, command, handle)[1] is not None:
            continue
        idle[handle] = root
        if wt_id not in kept_worktrees:
            count += 1

    if kept_worktrees:
        worktrees = local_read(runner, command, "worktree", "list") or {}
        cwds = lsof_processes(runner)
        for wt in worktrees.get("worktrees") or []:
            if not local_worktree(wt):
                continue
            wt_id = wt.get("id")
            if wt_id not in kept_worktrees or wt.get("isMainWorktree") is not False or wt.get("childWorktreeIds"):
                continue
            handles = by_worktree.get(wt_id, set())
            if handles and handles <= idle.keys() and worktree_can_close(
                runner, command, wt_id, wt.get("path"), {idle[h] for h in handles}, cwds
            ):
                count += 1
    if count:
        items = "item" if count == 1 else "items"
        return f"Use orca-session-cleanup to review the {count} {items} kept during cleanup."
    return None
