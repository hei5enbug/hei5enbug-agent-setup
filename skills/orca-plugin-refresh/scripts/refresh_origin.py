from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator, Mapping

import refresh_process as processes
from refresh_core import HANDLE, SESSION_CONTEXT, RefreshError

STALE_SECONDS = 24 * 3600
START_TOLERANCE_SECONDS = 2.0
READ_CHUNK_BYTES = 1024 * 1024
PROMPT_SCAN_BYTES = 64 * 1024 * 1024
META_BYTES = 1024 * 1024
ROOT_DEPTH = 8
HOST_TEXT_PREFIXES = ("<local-command-", "<system-reminder>", "<task-notification>")
PROMPT_ORIGINS = (None, "human", "peer")


def rollout_meta(path: str | Path) -> dict:
    """The payload of a rollout's first record, or an empty dict."""
    try:
        with Path(path).open("rb") as stream:
            record = json.loads(stream.readline(META_BYTES))
    except (OSError, ValueError):
        return {}
    payload = record.get("payload") if isinstance(record, dict) else None
    return payload if isinstance(payload, dict) else {}


def run_kind(meta: Mapping) -> str:
    """`subagent`, `exec` for a non-interactive run, or `interactive` for any other rollout."""
    source = meta.get("source")
    if isinstance(source, dict) and "subagent" in source:
        return "subagent"
    return "exec" if source == "exec" else "interactive"


def parent_thread(meta: Mapping) -> str | None:
    subagent = (meta.get("source") or {}).get("subagent") if isinstance(meta.get("source"), dict) else None
    spawn = subagent.get("thread_spawn") if isinstance(subagent, dict) else None
    parent = spawn.get("parent_thread_id") if isinstance(spawn, dict) else None
    return parent if isinstance(parent, str) and parent else None


def root_of(path: str, find_thread: Callable[[str], str | None]) -> str:
    """The rollout of the root thread a subagent rollout belongs to; a rollout that is no subagent, or whose root cannot be
    found, is its own root."""
    current = path
    for _ in range(ROOT_DEPTH):
        parent = parent_thread(rollout_meta(current)) if run_kind(rollout_meta(current)) == "subagent" else None
        found = find_thread(parent) if parent else None
        if found is None or found == current:
            return current
        current = found
    return current


def parse_time(value: object) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def iso(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).isoformat(timespec="seconds")


def reverse_lines(path: str | Path, limit: int = PROMPT_SCAN_BYTES) -> Iterator[bytes]:
    """The lines of a file from the last one backwards, reading at most `limit` bytes from the end."""
    with Path(path).open("rb") as stream:
        position = stream.seek(0, os.SEEK_END)
        tail, read = b"", 0
        while position > 0 and read < limit:
            step = min(READ_CHUNK_BYTES, position)
            position -= step
            stream.seek(position)
            lines = (stream.read(step) + tail).split(b"\n")
            tail, read = lines[0], read + step
            yield from reversed(lines[1:])
        if position == 0 and tail:
            yield tail


def claude_prompt(record: dict) -> bool:
    """A Claude Code user record that someone typed or another session sent: not a tool result, compaction summary,
    notification, or other record the host writes itself."""
    if record.get("type") != "user" or record.get("isCompactSummary") or record.get("isSidechain"):
        return False
    origin = record.get("origin")
    kind = origin.get("kind") if isinstance(origin, dict) else None
    if kind not in PROMPT_ORIGINS or (record.get("isMeta") and kind != "peer"):
        return False
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):
        types = {block.get("type") for block in content if isinstance(block, dict)}
        return "tool_result" not in types and bool(types & {"text", "image"})
    return isinstance(content, str) and not (kind is None and content.startswith(HOST_TEXT_PREFIXES))


def codex_prompt(record: dict) -> bool:
    payload = record.get("payload")
    if record.get("type") != "event_msg" or not isinstance(payload, dict):
        return False
    item = payload.get("item")
    return payload.get("type") == "user_message" or (
        payload.get("type") == "item_completed" and isinstance(item, dict) and item.get("type") == "UserMessage")


def last_prompt_at(path: str | Path | None, host: str) -> float | None:
    """The time of the last prompt record in a Claude Code transcript or a Codex rollout; None when none can be read."""
    is_prompt = claude_prompt if host == "claude" else codex_prompt
    try:
        for line in reverse_lines(path) if path else ():
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict) and is_prompt(record):
                return parse_time(record.get("timestamp"))
    except OSError:
        return None
    return None


def marker_for(handle: str) -> dict | None:
    directory = SESSION_CONTEXT.marker_directory()
    try:
        marker = json.loads((directory / f"{handle}.json").read_text(encoding="utf-8")) if directory else None
    except (OSError, ValueError):
        return None
    return marker if isinstance(marker, dict) else None


def sole_process(path: str, held: Mapping[str, list[int]], system: processes.ProcessOs) -> dict | None:
    """The one live Codex process that holds the rollout open, with its start time; None when none or several do."""
    pids = processes.holders(held, path)
    started = system.started_at(pids[0]) if len(pids) == 1 else None
    return {"pid": pids[0], "started": started, "rollout": path} if started is not None else None


def same_process(process: dict, system: processes.ProcessOs, sessions_root: Path) -> bool:
    """True when the rollout is still held open by exactly the process, with the same start time, that was recorded."""
    try:
        held = processes.open_rollouts(system, sessions_root, all_profiles=True)
    except RefreshError:
        return False
    current = sole_process(process["rollout"], held, system)
    return bool(current) and current["pid"] == process["pid"] and abs(current["started"] - process["started"]) < START_TOLERANCE_SECONDS


def agent_origin(pid: int, system: processes.ProcessOs, names: Mapping[int, str]) -> dict | None:
    """The Orca terminal's agent process in the parent chain of `pid`, nearest first."""
    for ancestor in processes.ancestor_pids(system, pid):
        host = Path(names.get(ancestor, "")).name
        args = system.read_args(ancestor) if host in ("claude", "codex") else None
        handle = args[1].get("ORCA_TERMINAL_HANDLE") if args else None
        if args and isinstance(handle, str) and HANDLE.fullmatch(handle) and processes.interactive_agent(host, args[0], args[1]):
            return {"handle": handle, "host": host, "via": "process_chain", "pid": ancestor}
    return None


def run_start(path: str, meta: Mapping) -> float | None:
    started = parse_time(meta.get("timestamp"))
    if started is not None:
        return started
    try:
        return Path(path).stat().st_ctime
    except OSError:
        return None


def origin_start(origin: dict, system: processes.ProcessOs) -> float | None:
    """The start time of the origin session's process, found through the parent chain or the terminal."""
    started = system.started_at(origin["pid"]) if origin.get("pid") else None
    if started is not None:
        return started
    try:
        session = processes.find_session_process(origin["handle"], system, origin["host"])
    except RefreshError:
        return None
    return system.started_at(session.pid) if session else None


def last_prompt(path: str, meta: Mapping, kind: str, origin: dict | None, process: dict | None,
                system: processes.ProcessOs) -> tuple[float | None, str]:
    """The time and its basis that judge a run's age: the last prompt of its origin session (of the rollout itself for an
    interactive one), else the start of that session's process, else the start of the run."""
    if kind == "interactive":
        host, transcript = "codex", path
        started = process["started"] if process else origin_start(origin, system) if origin else None
    elif origin:
        marker = marker_for(origin["handle"]) or {}
        host, transcript, started = marker.get("host", origin["host"]), marker.get("transcript_path"), origin_start(origin, system)
    else:
        return run_start(path, meta), "run_start"
    at = last_prompt_at(transcript, host)
    if at is not None:
        return at, "last_prompt"
    if started is not None:
        return started, "origin_process_start"
    return run_start(path, meta), "run_start"


def describe(path: str, handle: str | None, held: Mapping[str, list[int]], system: processes.ProcessOs, now: float) -> dict:
    """What is known about the run behind a root rollout: its kind, the Orca session that started it, the one live process
    that holds it open, and whether its origin session got a prompt in the last 24 hours."""
    meta = rollout_meta(path)
    kind = run_kind(meta)
    process = sole_process(path, held, system)
    origin = {"handle": handle, "host": "codex", "via": "marker"} if handle else None
    if origin is None and process:
        try:
            origin = agent_origin(process["pid"], system, dict(system.list_processes()))
        except RefreshError:
            origin = None
    at, basis = last_prompt(path, meta, kind, origin, process, system)
    stale = at is not None and now - at > STALE_SECONDS
    return {"kind": kind, "origin": origin, "origin_unknown": origin is None, "process": process, "stale": stale,
            "last_prompt": {"at": iso(at), "age_hours": round((now - at) / 3600, 1), "basis": basis} if at is not None else None,
            "cwd": meta.get("cwd") if isinstance(meta.get("cwd"), str) else None}
