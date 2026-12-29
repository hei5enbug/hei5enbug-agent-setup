from __future__ import annotations

import ctypes
import fcntl
import hashlib
import json
import math
import os
import re
import shlex
import sys
import tempfile
import time
from collections import defaultdict
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path

import parallel_limit
import refresh_claims as claims
import refresh_sessions as sessions
from refresh_composer import read_claude_draft
from refresh_core import HANDLE, RefreshError, claude_session_id, exclusive, now, plugin_state_path, read_marker, run, state_root
from refresh_dialog import dialog_open
from refresh_herdr import Apps, connect, own_handle
from refresh_host_record import message_content, plain_text, record_state
from refresh_orca import Orca
from refresh_mcp import mcp_commands, safe_resume_line
from refresh_process import (ProcessOs, SessionProcess, find_session_process, installed_release, launch_arguments,
                             scan_session_processes)
from refresh_reload import screen_report
from refresh_resume import READY_TIMEOUT, RECORD_REASONS, end_and_resume, resume_line, wait_for
from refresh_screen import screen_host, shell_prompt_empty

OPEN_MCP = re.compile(r"(?:^|[_-])(?:open|begin|start|connect|attach|create_session)(?:$|[_-])", re.I)
CLOSE_MCP = re.compile(r"(?:^|[_-])(?:close|commit|rollback|end|stop|detach|disconnect)(?:$|[_-])", re.I)
RUNTIME_COMMANDS = re.compile(r"^(?:<command-name>)?/(add-dir|mcp|plugin|settings|config|permissions)\b")
COMMAND_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.S)
MIB = 1024 * 1024


@dataclass(frozen=True)
class Sample:
    process: SessionProcess | None
    footprint_mib: float | None
    mcp_footprint_mib: dict[str, float]
    non_mcp_children: bool | None
    problem: str | None = None


def process_children() -> dict[int, list[int]]:
    children = defaultdict(list)
    for line in run(["ps", "-axo", "pid=,ppid="], timeout=5).stdout.splitlines():
        try:
            pid, parent = map(int, line.split())
        except ValueError as error:
            raise RefreshError("process_list_failed", "The process tree could not be read.") from error
        children[parent].append(pid)
    return children


def physical_bytes(pid: int) -> int | None:
    if sys.platform != "darwin":
        return None
    # rusage_info_v0: the 16-byte UUID precedes ten uint64_t fields.
    values = (ctypes.c_uint64 * 12)()
    try:
        result = ctypes.CDLL("libproc.dylib").proc_pid_rusage(pid, 0, ctypes.byref(values))
    except (AttributeError, OSError):
        return None
    return values[9] if result == 0 else None


def sample_tree(process, children, system) -> Sample:
    commands, incomplete = mcp_commands(process, system) if children.get(process.pid) else ({}, False)
    pending = [process.pid]
    visited = set()
    footprints = defaultdict(int)
    total, available, non_mcp, unknown = 0, True, False, False
    while pending:
        pid = pending.pop()
        server = None
        if pid in visited:
            return Sample(process, None, {}, None, "process_tree_unavailable")
        visited.add(pid)
        if pid != process.pid:
            child = system.read_args(pid)
            if child is None or not child[0]:
                unknown = True
            else:
                argv = child[0]
                key = (Path(argv[0]).name, *argv[1:])
                server = commands.get(key)
                if server is None:
                    if incomplete or key in commands:
                        unknown = True
                    else:
                        non_mcp = True
        size = physical_bytes(pid)
        if size is None:
            available = False
        else:
            total += size
            if server is not None:
                footprints[server] += size
        pending.extend(children.get(pid, ()))
    return Sample(process, round(total / MIB, 2) if available else None,
                  {key: round(value / MIB, 2) for key, value in footprints.items()},
                  None if unknown and not non_mcp else non_mcp, "mcp_attribution_unknown" if unknown else None)


def orca_agent_rows(orca: Orca) -> dict:
    listing = orca.call("worktree", "ps", "--limit", "10000")
    worktrees = listing.get("worktrees")
    if listing.get("truncated") or not isinstance(worktrees, list):
        return {}
    rows = {}
    repeated = set()
    for worktree in worktrees:
        agents = worktree.get("agents") if isinstance(worktree, dict) else None
        for agent in agents if isinstance(agents, list) else ():
            address = agent.get("address") if isinstance(agent, dict) else None
            if isinstance(address, str):
                if address in rows:
                    repeated.add(address)
                rows[address] = agent
    return {address: row for address, row in rows.items() if address not in repeated}


def idle_minutes(row: dict, at: float) -> float | None:
    began = row.get("stateStartedAt")
    if row.get("state") != "done" or type(began) not in (int, float) or not math.isfinite(began):
        return None
    elapsed = at - began / 1000
    return elapsed / 60 if began > 0 and elapsed >= 0 else None


def transcript_entries(path: object):
    if not isinstance(path, str):
        raise RefreshError("transcript_unreadable", "The session marker has no transcript path.")
    with open(path, "rb") as stream:
        before = os.fstat(stream.fileno())
        for line in stream:
            record = json.loads(line)
            if not isinstance(record, dict) or not line.endswith(b"\n"):
                raise RefreshError("transcript_unreadable", "The transcript contains an incomplete record.")
            yield record
        after = os.fstat(stream.fileno())
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise RefreshError("transcript_changed", "The transcript changed while it was read.")


def preserved_directory(command: str, args: list[str]) -> bool:
    tagged = COMMAND_ARGS.search(command)
    raw = tagged.group(1) if tagged else command.removeprefix("/add-dir")
    try:
        words = shlex.split(raw)
    except ValueError:
        return False
    if len(words) != 1 or not Path(words[0]).is_absolute():
        return False
    for index, arg in enumerate(args):
        if arg == f"--add-dir={words[0]}":
            return True
        if arg == "--add-dir":
            for directory in args[index + 1:]:
                if directory.startswith("-"):
                    break
                if directory == words[0]:
                    return True
    return False


def transcript_blockers(records, args: list[str]) -> tuple[list[str], str | None]:
    open_mcp = set()
    creations = set()
    tasks = set()
    todo_open = False
    changed = False
    mode = None
    for record in records:
        if isinstance(record.get("permissionMode"), str):
            mode = record["permissionMode"]
        content = message_content(record)
        text = (plain_text(content) or "").lstrip()
        match = RUNTIME_COMMANDS.match(text) if record.get("type") == "user" else None
        if match and (match[1] != "add-dir" or not preserved_directory(text, args)):
            changed = True
        for part in content if isinstance(content, list) else ():
            if not isinstance(part, dict):
                continue
            if part.get("type") == "tool_result" and part.get("tool_use_id") in creations:
                creations.discard(part["tool_use_id"])
                result = part.get("content")
                if part.get("is_error"):
                    continue
                body = result if isinstance(result, str) else " ".join(
                    item.get("text", "") for item in result if isinstance(item, dict) and isinstance(item.get("text"), str)
                ) if isinstance(result, list) else ""
                task = re.search(r"Task #(\d+) created\b", body)
                tasks.add(task[1] if task else part["tool_use_id"])
            if part.get("type") != "tool_use" or not isinstance(part.get("name"), str):
                continue
            name = part["name"]
            options = part.get("input") if isinstance(part.get("input"), dict) else {}
            if name == "TaskCreate":
                creations.add(part.get("id"))
            elif name == "TaskUpdate":
                task = options.get("taskId")
                if isinstance(task, str):
                    if options.get("status") in ("completed", "deleted"):
                        tasks.discard(task)
                    elif options.get("status") in ("pending", "in_progress"):
                        tasks.add(task)
            elif name == "TodoWrite":
                todo_open = any(not isinstance(todo, dict) or todo.get("status") != "completed"
                                for todo in options.get("todos", []))
            prefix, server, tool = (name.split("__", 2) + ["", ""])[:3]
            if prefix == "mcp" and server:
                if CLOSE_MCP.search(tool):
                    open_mcp.discard(server.casefold())
                elif OPEN_MCP.search(tool):
                    open_mcp.add(server.casefold())
    reasons = []
    if open_mcp:
        reasons.append("mcp_state_open")
    if changed:
        reasons.append("runtime_options_changed")
    if tasks or creations or todo_open:
        reasons.append("open_tasks")
    return reasons, mode


def permission_state(mode):
    # A transcript mode does not establish which session grants are active.
    return None, mode


def launch_permission_mode(arguments: list[str]) -> str:
    if "--dangerously-skip-permissions" in arguments:
        return "bypassPermissions"
    for index, option in enumerate(arguments):
        if option.startswith("--permission-mode="):
            return option.partition("=")[2]
        if option == "--permission-mode" and index + 1 < len(arguments):
            return arguments[index + 1]
    return "default"


def check_candidate(orca, terminal, row, sample, system, at, *, mail_held=False):
    handle = terminal["handle"]
    marker = read_marker(handle)
    session_id = claude_session_id(marker)
    transcript = (marker or {}).get("transcript_path")
    age = idle_minutes(row, at)
    process, line = sample.process, None
    failed = []
    if session_id is None:
        failed.append("session_id_unknown")
    verdict = record_state("claude", transcript, detailed=True)
    if verdict != "idle":
        failed.append(RECORD_REASONS.get(verdict, "busy"))
    try:
        screen, _ = orca.screen(handle)
        if dialog_open(screen):
            failed.append("dialog_open")
        elif screen_host(screen) != "claude":
            failed.append("screen_unavailable")
        report = screen_report(screen)
    except RefreshError:
        failed.append("screen_unavailable")
        report = None
    draft = read_claude_draft(orca, handle, system=system)
    if draft != "empty":
        failed.append("unsent_input" if draft == "text" else "input_unknown")
    pending = orca.mail_pending(handle, strict=True)
    if pending is None:
        failed.append("orchestration_inbox_unavailable")
    elif pending and not mail_held:
        failed.append("orchestration_mail_pending")
    args = None
    if process is None:
        failed.append(sample.problem or "process_not_found")
    else:
        claude = installed_release(system)[1]
        args = launch_arguments(claude, process.argv, system) if claude else None
        if args is None:
            failed.append("launch_arguments_unknown")
        elif session_id is not None:
            line = resume_line(claude, process.config_dir, args, session_id)
    try:
        if claims.holder(handle, strict=True):
            failed.append("session_claimed")
    except RefreshError as error:
        failed.append(error.code)
    if terminal.get("connected") is not True or terminal.get("writable") is not True:
        failed.append("terminal_unavailable")
    if age is None:
        failed.append("idle_time_unknown")
    elif age < 60:
        failed.append("idle_too_short")
    if sample.non_mcp_children is True:
        failed.append("non_mcp_child")
    elif sample.non_mcp_children is None:
        failed.append(sample.problem or "process_tree_unavailable")
    if sample.footprint_mib is None:
        failed.append("footprint_unavailable")
    try:
        hazards, last_mode = transcript_blockers(transcript_entries(transcript), args or [])
    except (OSError, ValueError, RefreshError):
        failed.append("transcript_unreadable")
    else:
        failed.extend(hazards)
        if process is not None:
            grant, mode = permission_state(last_mode)
            if grant is None:
                failed.append("permission_grants_unknown")
            elif grant:
                failed.append("session_permission_grant")
            if mode is None:
                failed.append("permission_mode_unknown")
            elif mode != launch_permission_mode(args or []):
                failed.append("permission_mode_changed")
    if (report or {}).get("errors") or (marker or {}).get("plugin_load_error"):
        failed.append("plugin_load_error")
    return age, "skipped" if failed else "would_resume", next(iter(failed), None), line


def write_log(record: dict) -> None:
    path = plugin_state_path() / "memory-resume.jsonl"
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=True) + "\n")


def transcript_prefix(path: str, length: int | None = None) -> tuple[int, str]:
    with open(path, "rb") as stream:
        length = os.fstat(stream.fileno()).st_size if length is None else length
        remaining = length
        digest = hashlib.sha256()
        while remaining:
            block = stream.read(min(remaining, MIB))
            if not block:
                raise RefreshError("transcript_changed", "The transcript is shorter after the resume.")
            digest.update(block)
            remaining -= len(block)
    return length, digest.hexdigest()


def prepend_comment(orca, worktree: str, line: str) -> None:
    selector = f"path:{worktree}"
    record = orca.call("worktree", "show", "--worktree", selector).get("worktree")
    if not isinstance(record, dict) or not isinstance(record.get("comment", ""), str):
        raise RefreshError("worktree_comment_unavailable", "Orca could not read the worktree comment.")
    previous = record.get("comment")
    orca.call("worktree", "set", "--worktree", selector, "--comment", f"{line}\n{previous}" if previous else line)


def save_notice(notice: str) -> None:
    directory = plugin_state_path() / "memory-resume-notices"
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=directory, prefix=".notice-", delete=False, mode="w", encoding="utf-8") as stream:
        stream.write(notice)
        name = Path(stream.name)
    name.rename(name.with_suffix(".txt"))


@contextmanager
def guard_failed_restart(orca, handle, system, exit_attempted):
    try:
        yield
    except (OSError, RefreshError) as error:
        if exit_attempted():
            reason = error.code if isinstance(error, RefreshError) else "resume_io_error"
            try:
                safe = close_failed_shell(orca, handle, system)
            except (OSError, RefreshError):
                safe = False
            if not safe:
                raise RefreshError(f"{reason}_and_shell_safety_unconfirmed", "The terminal could not be secured.") from error
        raise


def close_failed_shell(orca, handle, system) -> bool:
    if not any(item.get("handle") == handle for item in orca.terminals()):
        return True
    lines, draft = orca.screen(handle)
    if screen_host(lines) == "claude":
        return find_session_process(handle, system) is not None
    if not shell_prompt_empty(lines) or draft not in (None, ""):
        return False
    for host in ("claude", "codex"):
        found, unreadable = scan_session_processes(handle, system, host)
        if found or unreadable:
            return False
    lines, draft = orca.screen(handle)
    if not shell_prompt_empty(lines) or draft not in (None, ""):
        return False
    orca.close(handle)
    return all(item.get("handle") != handle for item in orca.terminals())


def restart_candidate(orca, terminal, sample, line, mail_hold, system, sleep, final_check, measure):
    handle = terminal["handle"]
    worktree = terminal.get("worktreePath")
    process = sample.process
    marker = read_marker(handle)
    session = claude_session_id(marker)
    if process is None or session is None or not isinstance(worktree, str) or not line:
        return "skipped", "resume_details_unavailable"
    if safe_resume_line(line, hide_paths=False) != line or "\n" in line or "\r" in line:
        return "skipped", "resume_line_sensitive"
    receipt = None
    resumed_ok = False
    before = None

    def exit_attempted():
        return before is not None and receipt is not None

    try:
        with claims.pinned(handle, strict=True), guard_failed_restart(orca, handle, system, exit_attempted):
            receipt = mail_hold.hold(handle)

            def ready(live):
                nonlocal before
                if handle not in live or claude_session_id(read_marker(handle)) != session:
                    return "session_changed"
                if find_session_process(handle, system) != process:
                    return "process_changed"
                reason = final_check(live[handle])
                if reason:
                    return reason
                before = transcript_prefix(marker["transcript_path"])
                return None

            entry = {"handle": handle, "host": "claude", "worktree": worktree}
            result = end_and_resume(orca, entry, {}, process, line, session, system, sleep,
                                    reload=False, readiness=ready)
            if result["status"] == "skipped":
                lines, _ = orca.screen(handle)
                if (find_session_process(handle, system) != process or screen_host(lines) != "claude"
                        or dialog_open(lines) or not orca.idle(handle)):
                    raise RefreshError("prompt_changed_after_mail_hold", "The original Claude Code prompt could not be confirmed.")
                receipt.release()
                return "skipped", result["detail"]
            if result["status"] != "done":
                raise RefreshError(result["detail"], "Claude Code could not be resumed.")
            resumed = read_marker(handle)
            if (claude_session_id(resumed) != session or before is None
                    or transcript_prefix(resumed["transcript_path"], before[0]) != before):
                raise RefreshError("transcript_changed", "The resumed transcript differs from the pre-exit transcript.")

            def idle_prompt():
                lines, _ = orca.screen(handle)
                return screen_host(lines) == "claude" and not dialog_open(lines) and orca.idle(handle)

            if not wait_for(idle_prompt, READY_TIMEOUT, sleep):
                raise RefreshError("resumed_prompt_not_idle", "The resumed Claude Code prompt did not become idle.")
            after = measure(handle).footprint_mib
            receipt.release()
            receipt = None
            resumed_ok = True
            start = f"{sample.footprint_mib:g} MiB" if sample.footprint_mib is not None else "unknown"
            end = f"{after:g} MiB" if after is not None else "unknown"
            prepend_comment(orca, worktree, f"{now()} Memory sweep resumed {handle}, {start} to {end}. Run: {line}")
            return "resumed", None
    except (OSError, RefreshError) as error:
        reason = error.code if isinstance(error, RefreshError) else "resume_io_error"
        if receipt is not None:
            notice = f"Memory sweep failed for {handle} ({reason}). Resume with `{line}`. {receipt.count()} held messages."
            save_notice(notice)
            try:
                prepend_comment(orca, worktree, f"{now()} {notice}")
            except RefreshError:
                return "failed", f"{reason}_and_comment_unavailable"
            return "failed", reason
        return ("failed" if resumed_ok else "skipped"), reason


def command_memory_sweep(mode: str, initiator: str, origin_session: str, *, lock_fd: int | None = None,
                         orca=None, pressure=None, measurements=None, check=None, mail_hold=None,
                         sleep=time.sleep, system=None) -> None:
    pressure = pressure or parallel_limit.memory_pressure_level
    warning = parallel_limit.PRESSURE_WARNING
    if mode == "off" or (pressure() or 0) < warning:
        return
    try:
        if lock_fd is not None:
            if not os.path.samestat(os.fstat(lock_fd), (state_root() / "memory-sweep.lock").stat()):
                return
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with exclusive("memory-sweep") if lock_fd is None else nullcontext():
            orca = orca if orca is not None else connect(Orca)
            own = own_handle()
            candidates = []
            for terminal in orca.terminals():
                handle = terminal.get("handle")
                if not isinstance(handle, str) or not HANDLE.fullmatch(handle) or handle in (initiator, own):
                    continue
                if ((sessions.marker_host(terminal) or sessions.agent_host(terminal)) == "claude"
                        and claude_session_id(read_marker(handle)) != origin_session):
                    candidates.append(terminal)
            if not candidates:
                return
            system = system or ProcessOs()
            try:
                rows = orca_agent_rows(orca) if check is None else {}
            except RefreshError:
                rows = {}
            if isinstance(orca, Apps):
                rows = {**rows, **orca.agent_rows()}
            try:
                children = process_children() if measurements is None else {}
            except RefreshError:
                children = None
            def measure(handle):
                if measurements is not None:
                    return measurements(handle)
                try:
                    process = find_session_process(handle, system)
                    if process is None:
                        return Sample(None, None, {}, None, "process_not_found")
                    tree = process_children() if handle in measured else children
                    if tree is None or process.pid not in tree.get(system.parent_pid(process.pid), ()):
                        return Sample(process, None, {}, None, "process_tree_unavailable")
                    measured.add(handle)
                    return sample_tree(process, tree, system)
                except RefreshError as error:
                    return Sample(None, None, {}, None, error.code)

            measured = set()
            samples = []
            for terminal in candidates:
                if (pressure() or 0) < warning:
                    return
                samples.append((terminal, measure(terminal["handle"])))
            samples.sort(key=lambda item: item[1].footprint_mib or -1, reverse=True)
            for terminal, sample in samples:
                if (pressure() or 0) < warning:
                    return
                handle = terminal["handle"]
                age, verdict, reason, line = (check or check_candidate)(
                    orca, terminal, rows.get(handle, {}), sample, system, time.time())
                if mode == "on" and mail_hold is not None and verdict == "would_resume":
                    def final_check(live):
                        if check is not None:
                            return check(orca, live, rows.get(handle, {}), measure(handle), system, time.time())[2]
                        fresh = orca_agent_rows(orca).get(handle, {})
                        return check_candidate(orca, live, fresh, measure(handle), system, time.time(), mail_held=True)[2]

                    verdict, reason = restart_candidate(
                        orca, terminal, sample, line, mail_hold, system, sleep, final_check, measure)
                write_log({
                    "time": now(), "terminal": handle, "footprint_mib": sample.footprint_mib,
                    "mcp_footprint_mib": sample.mcp_footprint_mib, "idle_minutes": age, "verdict": verdict,
                    "reason": reason, "resume_line": safe_resume_line(line),
                    **({"mcp_attribution": "unknown"} if sample.problem == "mcp_attribution_unknown" else {}),
                    **({"mail_hold": "mail_hold_unavailable"} if mode == "on" and mail_hold is None else {}),
                })
                if verdict == "failed":
                    return
    except RefreshError as error:
        if error.code != "already_running":
            raise
