#!/usr/bin/env python3
"""Read Orca's agent sessions, worktrees and leftover shells, or act on explicitly named shell rows.

With no arguments, the overview reads Orca, local processes and Git status. It writes nothing.
`worktrees_without_agent` lists every non-main worktree that no agent session runs in, with or without a terminal, and a
main worktree only while it still has a live terminal.
`renamed_main_worktrees` lists every main worktree that `worktree list` reports with a display name mode that is present
and not `automatic` and a name other than `<repository folder> \u00b7 <current branch>`, each with that name as
`recommended_name`, empty when the clone has no branch; when the read fails it is empty and a warning says so.
The sessions of a running Herdr core join the same `sessions[]`, and each row names its `app`. `apps` says which app was read.
Overview exit 0 on success, 2 with a one-line stderr reason when a required Orca read fails and neither Herdr nor a named
repository can be read.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Sequence

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))

from orca_workspace_name import repository_label  # noqa: E402

MESSAGE_LIMIT = 400
PROMPT_LIMIT = 160
READ_TIMEOUT_SECONDS = 60
MIB = 1024 * 1024
AUTOMATIC_NAME_MODE = "automatic"
NAME_SEPARATOR = " \u00b7 "

Runner = Callable[[Sequence[str]], "tuple[int, str, str]"]


class OverviewError(Exception):
    """A required Orca read failed."""


def subprocess_runner(argv: Sequence[str], *, input_text: str | None = None) -> tuple[int, str, str]:
    try:
        done = subprocess.run(
            list(argv), capture_output=True, encoding="utf-8", errors="surrogateescape", timeout=READ_TIMEOUT_SECONDS,
            stdin=subprocess.DEVNULL if input_text is None else None, input=input_text, check=False,
        )
    except FileNotFoundError:
        return 127, "", f"`{argv[0]}` was not found"
    except subprocess.TimeoutExpired:
        return 124, "", f"`{' '.join(argv[1:3])}` timed out"
    except OSError as error:
        return 126, "", f"`{argv[0]}` could not start: {error.strerror or error}"
    return done.returncode, done.stdout, done.stderr


def orca_command(env: dict[str, str]) -> list[str]:
    configured = env.get("ORCA_CLI_COMMAND")
    return [configured] if configured else ["orca"]


def read_result(runner: Runner, command: list[str], args: list[str]) -> dict:
    label = " ".join(args[:2])
    code, stdout, stderr = runner([*command, *args, "--json"])
    if code != 0:
        reason = (stderr or "").strip().splitlines()
        raise OverviewError(f"orca {label} failed: {reason[0] if reason else f'exit {code}'}")
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as error:
        raise OverviewError(f"orca {label} returned unreadable JSON") from error
    if not isinstance(payload, dict) or payload.get("ok") is False:
        raise OverviewError(f"orca {label} was rejected")
    result = payload.get("result", payload)
    if not isinstance(result, dict):
        raise OverviewError(f"orca {label} returned an unsupported result")
    return result


def squash(text: object) -> str:
    return re.sub(r"\s+", " ", text).strip() if isinstance(text, str) else ""


def keep_tail(text: object, limit: int) -> str:
    """A final message ends with what it asks, so keep its end."""
    text = squash(text)
    return text if len(text) <= limit else "…" + text[-(limit - 1) :]


def keep_head(text: object, limit: int) -> str:
    text = squash(text)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def branch_name(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    return value.removeprefix("refs/heads/")


def megabytes(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return round(value / MIB)


def minutes_since(started_ms: object, now_ms: int) -> int | None:
    if isinstance(started_ms, bool) or not isinstance(started_ms, (int, float)):
        return None
    return max(0, int((now_ms - started_ms) // 60000))


def memory_by_pane(result: dict | None) -> dict[str, int]:
    found: dict[str, int] = {}
    for worktree in (result or {}).get("worktrees") or []:
        for session in worktree.get("sessions") or []:
            pane, memory = session.get("paneKey"), session.get("memory")
            if isinstance(pane, str) and isinstance(memory, (int, float)) and not isinstance(memory, bool):
                found[pane] = int(memory)
    return found


def handles_by_pane(terminals: list[dict]) -> dict[str, str]:
    found: dict[str, str] = {}
    for terminal in terminals:
        tab, leaf, handle = terminal.get("tabId"), terminal.get("leafId"), terminal.get("handle")
        if isinstance(tab, str) and isinstance(leaf, str) and isinstance(handle, str):
            found[f"{tab}:{leaf}"] = handle
    return found


def read_worktrees(runner: Runner, command: list[str], warnings: list[str]) -> list[dict] | None:
    try:
        result = read_result(runner, command, ["worktree", "list"])
        if not complete_list(result, "worktrees"):
            raise OverviewError("orca worktree list returned an incomplete worktree list")
    except OverviewError as error:
        warnings.append(f"main-clone name check could not run: {error}")
        return None
    return result["worktrees"]


def renamed_main_worktrees(listed: list[dict]) -> list[dict]:
    rows = []
    for row in listed:
        if not (
            isinstance(row, dict)
            and row.get("isMainWorktree") is True
            and isinstance(row.get("displayNameMode"), str)
            and row["displayNameMode"] not in ("", AUTOMATIC_NAME_MODE)
        ):
            continue
        branch = branch_name(row.get("branch"))
        path = row.get("path")
        folder = repository_label(path) if isinstance(path, str) and branch else ""
        recommended = f"{folder}{NAME_SEPARATOR}{branch}" if folder and branch else ""
        if recommended and row.get("displayName") == recommended:
            continue
        rows.append(
            {
                "worktree_id": row.get("id"),
                "path": path,
                "display_name": row.get("displayName"),
                "display_name_mode": row["displayNameMode"],
                "branch": branch,
                "recommended_name": recommended,
            }
        )
    return rows


def build_overview(runner: Runner, now_ms: int, env: dict[str, str], *, include_shells: bool = True,
                   cleanup_repos: list[str] | None = None, cleanup_targets: list[str] | None = None,
                   approvals: list[list[str]] | None = None) -> dict:
    command = orca_command(env)
    current = env.get("ORCA_TERMINAL_HANDLE") or None
    warnings: list[str] = []

    ps = read_result(runner, command, ["worktree", "ps", "--agent-wait"])
    worktrees = ps.get("worktrees")
    if not isinstance(worktrees, list):
        raise OverviewError("orca worktree ps returned an unsupported worktree list")
    if ps.get("truncated") is True:
        warnings.append("worktree list was truncated, so some sessions are missing")

    terminal_result = read_result(runner, command, ["terminal", "list"])
    terminals = terminal_result.get("terminals")
    if not isinstance(terminals, list):
        raise OverviewError("orca terminal list returned an unsupported terminal list")
    if include_shells:
        terminal_result = expand_terminal_list(terminal_result, lambda args: read_result(runner, command, args))
        terminals = terminal_result["terminals"]
    if terminal_result.get("truncated") is True:
        warnings.append("terminal list was truncated, so some terminal handles may be missing")
    handles = handles_by_pane([t for t in terminals if isinstance(t, dict)])

    memory_result: dict | None = None
    try:
        memory_result = read_result(runner, command, ["diagnostics", "memory"])
    except OverviewError as error:
        warnings.append(f"memory is unknown: {error}")
    memory = memory_by_pane(memory_result)
    host = (memory_result or {}).get("host") or {}

    sessions: list[dict] = []
    without_agent: list[dict] = []
    for worktree in worktrees:
        if not isinstance(worktree, dict):
            continue
        agents = [a for a in worktree.get("agents") or [] if isinstance(a, dict)]
        base = {
            "worktree_id": worktree.get("worktreeId"),
            "repo": worktree.get("repo"),
            "display_name": worktree.get("displayName"),
            "branch": branch_name(worktree.get("branch")),
            "path": worktree.get("path"),
            "board_status": worktree.get("workspaceStatus"),
            "comment": worktree.get("comment") or "",
            "is_main_worktree": bool(worktree.get("isMainWorktree")),
            "host_id": worktree.get("hostId"),
        }
        if not agents:
            live = worktree.get("liveTerminalCount")
            live = live if isinstance(live, int) and not isinstance(live, bool) and live > 0 else 0
            if worktree.get("isArchived") is True or (base["is_main_worktree"] and live == 0):
                continue
            own = [t.get("handle") for t in terminals if isinstance(t, dict) and t.get("worktreeId") == worktree.get("worktreeId")]
            without_agent.append(
                {
                    **base,
                    "parent_worktree_id": worktree.get("parentWorktreeId"),
                    "child_count": len(worktree.get("childWorktreeIds") or []),
                    "live_terminals": live,
                    "terminal_handles": [h for h in own if isinstance(h, str)],
                }
            )
            continue
        for agent in agents:
            pane = agent.get("paneKey")
            handle = handles.get(pane) if isinstance(pane, str) else None
            used = memory.get(pane) if isinstance(pane, str) else None
            if used is None and memory_result is not None:
                warnings.append(f"memory not matched for {base['display_name'] or base['repo']} ({pane})")
            sessions.append(
                {
                    "app": "orca",
                    **base,
                    "parent_worktree_id": worktree.get("parentWorktreeId"),
                    "child_count": len(worktree.get("childWorktreeIds") or []),
                    "pane_key": pane,
                    "agent_type": agent.get("agentType"),
                    "conversation_name": agent.get("conversationName"),
                    "state": agent.get("state"),
                    "minutes_in_state": minutes_since(agent.get("stateStartedAt"), now_ms),
                    "interrupted": bool(agent.get("interrupted")),
                    "last_assistant_message": keep_tail(agent.get("lastAssistantMessage"), MESSAGE_LIMIT),
                    "prompt": keep_head(agent.get("prompt"), PROMPT_LIMIT),
                    "memory_mb": megabytes(used),
                    "terminal_handle": handle,
                    "is_current": current is not None and handle == current,
                }
            )
            if handle is None:
                warnings.append(f"no terminal matched {base['display_name'] or base['repo']} ({pane})")

    listed = read_worktrees(runner, command, warnings)
    paired = env.get("ORCA_ENVIRONMENT", "local").strip().casefold() != "local" or env.get("ORCA_PAIRING_CODE")
    shells = []
    if include_shells:
        from shell_cleanup import local_read, shell_rows

        local_ps, local_terminal_result, local_memory, local_worktrees = ps, terminal_result, memory_result, listed or []
        if paired:
            local_ps = local_read(runner, command, "worktree", "ps", "--agent-wait") or {}
            local_terminal_result = local_read(runner, command, "terminal", "list") or {}
            local_terminal_result = expand_terminal_list(local_terminal_result, lambda args: local_read(runner, command, *args))
            local_memory = local_read(runner, command, "diagnostics", "memory")
            local_worktrees = (local_read(runner, command, "worktree", "list") or {}).get("worktrees") or []
            if not isinstance(local_terminal_result.get("terminals"), list):
                warnings.append("the local terminal list could not be read")
        local_terminals = local_terminal_result.get("terminals") or []
        local_agent_worktrees = local_ps.get("worktrees") or []
        complete = all(complete_list(result, key) for result, key in (
            (local_ps, "worktrees"), (local_terminal_result, "terminals"),
        ))
        shells, known_agent_worktrees = shell_rows(
            runner, command, now_ms, env, local_terminals, local_memory, local_agent_worktrees, local_worktrees,
            without_agent if local_ps is ps else [], complete,
        )
        if local_ps is ps:
            without_agent = [row for row in without_agent if row["worktree_id"] not in known_agent_worktrees]

    data = {
        "host_total_mb": megabytes(host.get("totalMemory")),
        "host_available_mb": megabytes(host.get("availableMemory")),
        "current_terminal_handle": current,
        "sessions": sessions,
        "worktrees_without_agent": without_agent,
        "shells_without_agent": shells,
        "renamed_main_worktrees": renamed_main_worktrees(listed or []),
        "warnings": warnings,
    }
    if include_shells:
        from worktree_cleanup import Cleanup, inventory

        scope = cleanup_repos or [item[1] for item in approvals or ()]
        git_rows, managed = inventory(runner, command, None if paired else listed, warnings, scope)
        data.update(git_rows)
        if cleanup_repos is not None or approvals:
            if paired or listed is None or not complete_list(ps, "worktrees") or not complete_list(terminal_result, "terminals"):
                warnings.append("automatic cleanup requires complete local worktree, session and terminal lists")
                data["cleanup"] = []
            else:
                data["cleanup"] = Cleanup(runner, command, env, data).run(managed, cleanup_repos or [],
                                                                       cleanup_targets or [], approvals)
    return data


def without_orca(runner: Runner, env: dict[str, str], reason: str, herdr: dict, repos: list[str] | None, targets: list[str] | None,
                 approvals: list[list[str]] | None) -> dict:
    """The overview when Orca cannot be read: only the Git part, for the named repositories or those of the Herdr sessions."""
    from worktree_cleanup import INVENTORY_KEYS, Cleanup, inventory

    warnings = [f"Orca was not read: {reason}"]
    data = {"host_total_mb": None, "host_available_mb": available_memory(), "current_terminal_handle": env.get("HC_TERMINAL_ID") or None,
            "sessions": [], "worktrees_without_agent": [], "shells_without_agent": [], "renamed_main_worktrees": [], "warnings": warnings}
    named = [*(repos or []), *(item[1] for item in approvals or ())]
    paths = dict.fromkeys(named or [row["repo_path"] for row in herdr["sessions"] if row["repo_path"]])
    found, managed = inventory(runner, orca_command(env), [], warnings, repos=[{"path": os.path.abspath(path)} for path in paths])
    if not herdr["app"].get("read") and not any(repository_reads(runner, path) for path in paths):
        raise OverviewError(reason)
    data.update({key: found[key] for key in INVENTORY_KEYS})
    if repos is not None or approvals:
        # A repository of an installed Orca can hold worktrees that Orca manages, which only Orca can tell.
        unread = "Orca was not read, so it is unknown whether Orca manages this worktree" if shutil.which(orca_command(env)[0]) else None
        data["cleanup"] = Cleanup(runner, orca_command(env), env, data, unread).run(managed, repos or [], targets or [], approvals)
    return data


def repository_reads(runner: Runner, path: str) -> bool:
    return runner(["git", "-C", path, "rev-parse", "--git-dir"])[0] == 0


def available_memory() -> int | None:
    import session_memory

    return session_memory.available_mb()


def with_herdr(data: dict, herdr: dict, orca: dict) -> dict:
    """One overview of both apps; a session that Herdr runs is listed beside those of Orca."""
    data = {**data, "apps": {"orca": orca, "herdr": herdr["app"]}}
    if not herdr["app"]["running"]:
        return data
    return {**data, "sessions": [*data["sessions"], *herdr["sessions"]], "warnings": [*data["warnings"], *herdr["warnings"]],
            "herdr_finished": {"count": len(herdr["finished"]), "terminals": herdr["finished"]}, "herdr_sleeping": herdr["sleeping"]}


def expand_terminal_list(result: dict, read: Callable[[list[str]], dict | None]) -> dict:
    rows = result.get("terminals")
    if not isinstance(rows, list):
        return result
    total = result.get("totalCount")
    if not result.get("truncated") and (type(total) is not int or total <= len(rows)):
        return result
    limit = max(200, len(rows) * 2, total if type(total) is int else 0)
    try:
        expanded = read(["terminal", "list", "--limit", str(limit)])
    except OverviewError:
        return result
    more = (expanded or {}).get("terminals")
    return expanded if isinstance(more, list) and len(more) >= len(rows) else result


def complete_list(result: dict, key: str) -> bool:
    rows = result.get(key)
    scope = result.get("hostScope")
    omitted = scope.get("omittedHostIds") if isinstance(scope, dict) else None
    return (isinstance(rows, list) and not result.get("truncated")
            and result.get("totalCount", len(rows)) == len(rows) and "local" not in (omitted or ()))


def main(
    argv: Sequence[str] | None = None,
    runner: Runner = subprocess_runner,
    now_ms: int | None = None,
    env: dict[str, str] | None = None,
) -> int:
    args = list(argv if argv is not None else sys.argv[1:])
    env = dict(os.environ if env is None else env)
    cleanup_repos, cleanup_targets, approvals = None, None, None
    if "--cleanup-safe" in args or "--cleanup-approved" in args:
        parser = argparse.ArgumentParser(allow_abbrev=False)
        mode = parser.add_mutually_exclusive_group(required=True)
        mode.add_argument("--cleanup-safe", action="store_true")
        mode.add_argument("--cleanup-approved", action="append", nargs=4, metavar=("KIND", "REPO", "TARGET", "HEAD"))
        parser.add_argument("--repo", action="append", default=[])
        parser.add_argument("--target", action="append", default=[])
        selected = parser.parse_args(args)
        cleanup_repos, cleanup_targets, approvals = selected.repo, selected.target, selected.cleanup_approved
    elif args:
        return action(args, runner, env)
    from herdr_sessions import read as read_herdr

    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    herdr = read_herdr(runner, now_ms, env, lambda text: keep_tail(text, MESSAGE_LIMIT))
    try:
        try:
            overview, orca = build_overview(runner, now_ms, env, cleanup_repos=cleanup_repos, cleanup_targets=cleanup_targets,
                                            approvals=approvals), {"read": True}
        except OverviewError as error:
            if not herdr["app"].get("read") and not cleanup_repos and not approvals:
                raise
            overview, orca = without_orca(runner, env, str(error), herdr, cleanup_repos, cleanup_targets, approvals), {"read": False, "reason": str(error)}
        overview = with_herdr(overview, herdr, orca)
    except OverviewError as error:
        print(str(error), file=sys.stderr)
        return 2
    print(json.dumps(overview, ensure_ascii=False, indent=1))
    return 0


def action(argv: list[str], runner: Runner, env: dict[str, str]) -> int:
    from shell_cleanup import close_approved, recommendation

    parser = argparse.ArgumentParser(allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--close-shell", action="append", nargs=3, metavar=("HANDLE", "PTY_ID", "INCARNATION_ID"))
    mode.add_argument("--session-tab", nargs=4, metavar=("SESSION", "HANDLE", "PTY_ID", "INCARNATION_ID"))
    parser.add_argument("--intent", choices=("end-and-clean-up", "sleep", "resume", "unclear"))
    parser.add_argument("--replacement")
    parser.add_argument("--handoff-complete", action="store_true")
    mode.add_argument("--recommend-cleanup", action="store_true")
    parser.add_argument("--kept-shell", action="append", default=[])
    parser.add_argument("--kept-worktree", action="append", default=[])
    try:
        args = parser.parse_args(argv)
    except SystemExit as error:
        return error.code
    if args.session_tab:
        from session_tab import session_tab

        if args.kept_shell or args.kept_worktree or not all(args.session_tab) or args.replacement == "":
            return 2
        result = session_tab(runner, orca_command(env), env, args)
        print(json.dumps({args.session_tab[1]: result}, ensure_ascii=False))
        return int(result["status"] not in ("closed", "keep"))
    if args.intent or args.replacement is not None or args.handoff_complete:
        return 2
    if args.close_shell:
        if args.kept_shell or args.kept_worktree or not all(all(identity) for identity in args.close_shell):
            return 2
        results = close_approved(runner, orca_command(env), args.close_shell, env)
        print(json.dumps(results, ensure_ascii=False))
        return int(any(row["status"] != "closed" for row in results.values()))
    line = recommendation(runner, orca_command(env), set(args.kept_shell), set(args.kept_worktree), env)
    if line:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
