"""Record the shell terminals a session creates and close them when eligible."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from typing import TYPE_CHECKING

import orca_cleanup_state
import orca_terminal_cleanup
import worktree_creation_form
from orca_placement_hook import orca_arguments
from required_checks_hook import segments_of

if TYPE_CHECKING:
    from orca_status_hook import State


def result_record(payload: dict | None, key: str):
    result = payload.get("result") if isinstance(payload, dict) else None
    return result.get(key) if isinstance(result, dict) else None


def worktree_record(record: object) -> dict | None:
    return record if isinstance(record, dict) and isinstance(record.get("id"), str) and record["id"] else None


def response_text(event: dict) -> str:
    response = event.get("tool_response")
    if isinstance(response, dict):
        return "\n".join(str(response.get(name) or "") for name in ("stdout", "output") if response.get(name))
    return response if isinstance(response, str) else ""


def creation_result(event: dict) -> tuple[dict, bool] | None:
    output = response_text(event).strip()
    if output.startswith("Chunk ID:"):
        header, marker, output = output.partition("\nOutput:\n")
        if not marker:
            header, marker, output = header.partition("\nFinal output:\n")
        if not marker or not re.search(r"(?m)^Process exited with code 0$", header):
            return None
    try:
        payload = json.loads(output)
    except ValueError:
        return None
    result = payload.get("result") if isinstance(payload, dict) and payload.get("ok") is True else None
    if not isinstance(result, dict):
        return None
    replay = any(
        isinstance(item, dict) and any(item.get(key) for key in ("replayed", "joined", "replayOnly"))
        for item in (payload, result, result.get("receipt"))
    )
    return result, replay


def terminal_runner(run: orca_terminal_cleanup.Run, environment: str | None) -> orca_terminal_cleanup.Run:
    if not environment:
        return run
    return lambda *args: run(*args, "--environment", environment)


def terminal_identity(terminal: object) -> dict | None:
    keys = ("handle", "ptyId", "worktreeId")
    if isinstance(terminal, dict) and all(isinstance(terminal.get(key), str) and terminal[key] for key in keys):
        return {key: terminal[key] for key in keys}
    return None


def record_terminal(event: dict, state: State, make_runner: Callable[[], orca_terminal_cleanup.Run]) -> None:
    tool_input = event.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if state.path is None or event.get("tool_name") != "Bash" or not isinstance(command, str) or "orca" not in command:
        return
    segments = segments_of(command)
    args = orca_arguments(segments[0]) if len(segments) == 1 else None
    if not args or args[:2] not in (["terminal", "create"], ["worktree", "create"]):
        return
    if args[:2] == ["worktree", "create"] and worktree_creation_form.standalone_orca_create(command) is None:
        return
    if orca_cleanup_state.has_option(args, "--pairing-code"):
        return
    environment = orca_cleanup_state.literal(orca_cleanup_state.last_value(args, "--environment"))
    if environment is None and orca_cleanup_state.has_option(args, "--environment"):
        return
    creation = creation_result(event)
    if creation is None:
        return
    result, replay = creation
    worktree = worktree_record(result.get("worktree")) if args[0] == "worktree" else None
    if replay or orca_cleanup_state.has_option(args, "--retry-request", "--retry-launch"):
        if worktree is not None:
            record = owned_record(state, worktree["id"], first=True)
            if record is not None and record.get("environment") == environment:
                record["first"] = False
                state.save()
        return
    run = terminal_runner(make_runner(), environment)
    first = False
    if args[0] == "worktree":
        if worktree is None or worktree.get("isMainWorktree") is not False:
            return
        host = worktree.get("executionHostId") or orca_cleanup_state.last_value(args, "--host")
        owner = orca_terminal_cleanup.owner_host(host, environment)
        rows = orca_terminal_cleanup.worktree_terminals(run, worktree["id"], owner)
        if rows is None or len(rows) != 1:
            return
        terminal = rows[0]
        terminal_receipt = result.get("terminal")
        opened = terminal_receipt.get("handle") if isinstance(terminal_receipt, dict) else result.get("terminalHandle")
        if opened is not None and opened != terminal.get("handle"):
            return
        first = (
            not orca_cleanup_state.has_option(args, "--agent")
            and isinstance(terminal.get("executionHostId"), str) and bool(terminal["executionHostId"].strip())
            and terminal["executionHostId"] != "runtime:unresolved-owner"
            and (host is None or terminal["executionHostId"] == host)
        )
    else:
        terminal = result.get("terminal")
        if isinstance(terminal, dict) and not terminal_identity(terminal):
            handle = terminal.get("handle")
            if not isinstance(handle, str) or not handle or handle == os.environ.get("ORCA_TERMINAL_HANDLE"):
                return
            shown = result_record(run("terminal", "show", "--terminal", handle), "terminal")
            if not isinstance(shown, dict) or any(
                terminal.get(key) is not None and shown.get(key) != terminal[key]
                for key in ("handle", "ptyId", "worktreeId", "executionHostId")
            ):
                return
            terminal = shown
    identity = terminal_identity(terminal)
    if identity is None or identity["handle"] == os.environ.get("ORCA_TERMINAL_HANDLE"):
        return
    if any(terminal_identity(row) == identity for row in state.terminals):
        return
    state.terminals = [*state.terminals, {
        **identity, "sessionId": state.path.stem, "executionHostId": terminal.get("executionHostId"),
        "environment": environment, "first": first,
    }][-orca_cleanup_state.MAX_RECORDS:]
    state.save()


def owned_record(state: State, target: str, first: bool = False) -> dict | None:
    if state.path is None:
        return None
    key = "worktreeId" if first else "handle"
    matches = [
        row for row in state.terminals
        if terminal_identity(row) and row.get("sessionId") == state.path.stem
        and row[key] == target and (not first or row.get("first") is True)
    ]
    return matches[0] if len(matches) == 1 else None


def unclosed_reason(state: State, record: dict, run: orca_terminal_cleanup.Run, first: bool = False) -> str | None:
    """Close a recorded shell when every check passes and return None, else return the check that stopped it."""
    if record.get("keep"):
        return "the terminal was kept open for the user"
    environment = record.get("environment")
    run = terminal_runner(run, environment)
    host = orca_terminal_cleanup.owner_host(record.get("executionHostId"), environment)
    rows, reason = orca_terminal_cleanup.terminal_list(run, record["worktreeId"], host)
    if rows is None:
        return reason
    if first and len(rows) != 1:
        return f"the worktree holds {len(rows)} terminals, not only the one its creation opened"
    handle = record["handle"]
    matches = [row for row in rows if row["handle"] == handle]
    if not matches and not first:
        state.terminals.remove(record)
        state.save()
        return "Orca no longer lists the terminal, so its record was dropped"
    if len(matches) != 1:
        return "Orca does not list the recorded terminal in its worktree"
    if not orca_terminal_cleanup.owned_shell(matches[0], record):
        return "the terminal is not the recorded shell, or it runs an agent, a process, or holds a draft"
    idle = (orca_terminal_cleanup.never_used(run, handle, record["ptyId"]) if first else
            orca_terminal_cleanup.idle_shell(run, handle, record["ptyId"]))
    if not idle:
        return "the terminal is not a shell with an empty prompt, or its output or screen could not be read in full"
    closed = run("terminal", "close", "--terminal", handle)
    if closed is None or closed.get("ok") is not True or result_record(closed, "closed") == 0:
        return "Orca did not confirm the close"
    state.terminals.remove(record)
    state.save()
    return None


def close_recorded(state: State, record: dict, run: orca_terminal_cleanup.Run, first: bool = False) -> bool:
    return unclosed_reason(state, record, run, first) is None


def unrecorded_reason(run: orca_terminal_cleanup.Run, worktree: str, verb_target: str) -> str:
    """Say why this session has no first-terminal record for a worktree, reading Orca's terminal list once more."""
    shown = result_record(run("worktree", "show", "--worktree", f"id:{worktree}"), "worktree")
    host = shown.get("executionHostId") if isinstance(shown, dict) else None
    _, reason = orca_terminal_cleanup.terminal_list(run, worktree, orca_terminal_cleanup.owner_host(host))
    if reason is not None:
        return f"{reason}, so the first terminal of {verb_target} was never recorded"
    return (f"this session recorded no single first terminal of worktree {verb_target} from a fresh creation: the "
            "hook records one only from a standalone `orca worktree create ... --json` that opened a single shell")


def keep_mentioned_terminals(event: dict, state: State) -> None:
    message = event.get("last_assistant_message")
    if not isinstance(message, str):
        return
    kept = False
    for row in state.terminals:
        handle = row.get("handle")
        if isinstance(handle, str) and handle and not row.get("keep") and re.search(
            rf"(?<![\w-]){re.escape(handle)}(?![\w-])", message
        ):
            row["keep"] = True
            kept = True
    if kept:
        state.save()
