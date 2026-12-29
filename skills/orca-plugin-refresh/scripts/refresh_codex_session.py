from __future__ import annotations

import json
import os
import re
import shlex
import time
from pathlib import Path
from typing import Mapping, Sequence

import refresh_origin as origin
import refresh_process as processes
from refresh_core import HANDLE, HERDR, SESSION_CONTEXT, RefreshError, handle_in, herdr_marker_folder
from refresh_install import CODEX_TURN_ENV, codex_home
from refresh_orca import Orca
from refresh_process import ProcessOs, find_session_process

THREAD_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
OPTION = re.compile(r"^\s{2,}((?:-[\w?],\s+)?--[\w-]+)(?:\s+(\[[^]]+\]|<[^>]+>))?")
STARTUP_UPDATE_KEY = "check_for_update_on_startup"
RELEASE_BANNER = re.compile(r"^\s*(?:[│╭]\s*)?(?:>_\s*)?OpenAI Codex \(v(\d+(?:\.\d+)+)\)")
RESUME_DETAILS = {"codex_plugin_folder_replaced", "codex_cli_outdated"}


def rollout_identity(marker: dict | None) -> tuple[str | None, bool]:
    path = (marker or {}).get("transcript_path")
    if not isinstance(path, str):
        return None, False
    identity = None
    try:
        with Path(path).open(encoding="utf-8") as stream:
            for line in stream:
                record = json.loads(line)
                payload = record.get("payload", {})
                if record.get("type") == "session_meta":
                    value = payload.get("id")
                    identity = value if isinstance(value, str) and THREAD_ID.fullmatch(value) else None
                if record.get("type") == "turn_context" or (record.get("type") == "event_msg" and payload.get("type") == "task_started"):
                    return identity, True
    except (OSError, ValueError, AttributeError):
        return None, False
    return identity, False


def replacement_times(marker: dict | None, target: dict) -> list[float]:
    times = [item.get("installed_at") for item in [target, *target.get("plugins", [])]]
    times = [value for value in times if isinstance(value, (int, float))]
    return times if times and rollout_identity(marker)[1] else []


def codex_process(handle: str, system: ProcessOs) -> processes.SessionProcess | None:
    try:
        return find_session_process(handle, system, "codex")
    except RefreshError:
        return None


def predates_install(times: list[float], started: float | None) -> bool | None:
    if not times:
        return False
    return any(started < installed for installed in times) if started is not None else None


def running_release(process: processes.SessionProcess, marker: dict | None = None) -> str | None:
    release = processes.release_of(process.exe)
    if release:
        return release
    path = (marker or {}).get("transcript_path")
    if isinstance(path, str) and "resume" not in process.argv[1:]:
        version = origin.rollout_meta(path).get("cli_version")
        if isinstance(version, str) and (release := processes.codex_version(version)):
            return release
    return None


def screen_release(lines: Sequence[str]) -> str | None:
    return next((match[1] for line in reversed(lines) if (match := RELEASE_BANNER.match(line))), None)


def release_report(orca: Orca, handle: str, process: processes.SessionProcess, marker: dict, installed: str) -> dict:
    running = running_release(process, marker)
    if running is None:
        try:
            running = screen_release(orca.screen(handle)[0])
        except RefreshError:
            pass
    if running and processes.release_key(running) < processes.release_key(installed):
        return {"release": running, "host_release_outdated": {"running": running, "installed": installed}}
    return {"release": running} if running else {}


def plan_resume(orca: Orca, entry: dict, marker: dict | None, target: dict, releases: dict[str, str | None],
                system: ProcessOs | None) -> None:
    if marker is None:
        return
    system = system or ProcessOs()
    if "codex" not in releases:
        releases["codex"] = (target.get("codex_cli") or {}).get("after") or processes.installed_release(system, host="codex")[0]
    installed, times = releases["codex"], replacement_times(marker, target)
    if not installed and not times:
        return
    handle = entry["handle"]
    process = codex_process(handle, system)
    if installed and process:
        entry.update(release_report(orca, handle, process, marker, installed))
    replaced = predates_install(times, system.started_at(process.pid) if times and process else None)
    if replaced:
        detail = "codex_plugin_folder_replaced"
    elif entry.get("host_release_outdated"):
        detail = "codex_cli_outdated"
    elif replaced is None:
        detail = "codex_process_unavailable"
    else:
        return
    entry.update(status="skipped", detail=detail, actions=[])


def resume_arguments(argv: tuple[str, ...], help_text: str | None) -> list[str] | None:
    table = {}
    for line in (help_text or "").splitlines():
        match = OPTION.match(line)
        if match:
            for option in match[1].split(", "):
                table[option.strip()] = bool(match[2])
    if not table:
        return None
    kept = []
    items = list(argv[1:])
    index = 0
    while index < len(items):
        token = items[index]
        index += 1
        if token == "--":
            break
        if not token.startswith("-"):
            if token in {"exec", "fork", "app-server", "mcp-server"}:
                return None
            continue
        name, separator, value = token.partition("=")
        if name in {"--last", "--all"}:
            continue
        if name not in table:
            return None
        values = []
        if table[name] and not separator:
            if index >= len(items):
                return None
            values = [items[index]]
            index += 1
        config = value if separator else next(iter(values), "")
        if name in {"-c", "--config"} and config.partition("=")[0].strip() == STARTUP_UPDATE_KEY:
            continue
        kept.extend([token, *values])
    return kept


def resume_line(executable: str, config_dir: str | None, arguments: list[str], thread_id: str) -> str:
    prefix = [f"CODEX_HOME={shlex.quote(config_dir)}"] if config_dir else []
    return " ".join([*prefix, shlex.quote(executable), "resume", shlex.quote(thread_id),
                     *(shlex.quote(item) for item in arguments), "-c", f"{STARTUP_UPDATE_KEY}=false"])


def resumes_thread(argv: tuple[str, ...], thread_id: str) -> bool:
    return argv[1:3] == ("resume", thread_id)


ROLLOUT_META_BYTES = 1024 * 1024


def rollout_cwd(path: str) -> str | None:
    """The working folder in a rollout's first record; no prompt text is read."""
    try:
        with Path(path).open("rb") as stream:
            record = json.loads(stream.readline(ROLLOUT_META_BYTES))
    except (OSError, ValueError):
        return None
    payload = record.get("payload") if isinstance(record, dict) else None
    cwd = payload.get("cwd") if isinstance(payload, dict) else None
    return cwd if isinstance(cwd, str) else None


def marker_handles() -> dict[str, str]:
    """Each Codex session marker's rollout path mapped to the handle of the terminal that wrote it."""
    directory = SESSION_CONTEXT.marker_directory()
    found: dict[str, str] = {}
    try:
        files = [(file, file.stem) for file in sorted(directory.glob("*.json"))] if directory is not None else []
        files += [(file, HERDR + file.stem.replace("-", ":")) for file in sorted(herdr_marker_folder().glob("*.json"))]
    except OSError:
        return found
    for file, handle in files:
        try:
            marker = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        path = marker.get("transcript_path") if isinstance(marker, dict) else None
        if isinstance(marker, dict) and marker.get("host") == "codex" and isinstance(path, str) and HANDLE.fullmatch(handle):
            found[path] = handle
    return found


def thread_rollout(thread: str | None) -> str | None:
    """The newest rollout file of a Codex thread, however long ago it was written."""
    found: list[tuple[float, str]] = []
    for folder, _, names in os.walk(codex_home() / "sessions") if thread else ():
        for name in names:
            if name.startswith("rollout-") and name.endswith(f"-{thread}.jsonl"):
                try:
                    found.append(((Path(folder) / name).stat().st_mtime, str(Path(folder) / name)))
                except OSError:
                    continue
    return max(found)[1] if found else None


def refreshable_now(rollouts: list[str], gate: RefreshError | None) -> bool:
    """True when the install gate holds none of the session's rollouts and gives no other reason, so a busy session can be
    refreshed without waiting for the install."""
    if gate is None:
        return True
    if gate.code in {"update_deferred_unknown_session_state", "update_deferred_active_session"}:
        return False
    return not set(rollouts) & set(gate.details.get("rollouts", []))


def gate_sessions(error: RefreshError, environ: Mapping[str, str] = os.environ, system: processes.ProcessOs | None = None,
                  now: float | None = None) -> list[dict]:
    """The Codex sessions an install gate names, one per Orca terminal, per markerless run, and per root thread whose
    subagent rollouts are busy, each with the facts `refresh_origin.describe` finds. A rollout no marker names is
    `outside_orca`. A markerless run that is not interactive and not stale is marked `auto_wait`. The session running the
    command, when the gate is `update_deferred_active_session`, comes first and is marked `own`."""
    rollouts = [path for path in error.details.get("rollouts", []) if isinstance(path, str)]
    markers = marker_handles()
    marker_paths = {os.path.realpath(path): path for path in markers}
    system = system or processes.ProcessOs()
    held = error.details.get("holders")
    if held is None:
        try:
            held = processes.open_rollouts(system, codex_home() / "sessions")
        except RefreshError:
            held = {}
    now = time.time() if now is None else now

    def find_thread(thread: str) -> str | None:
        return next((path for path in rollouts if origin.rollout_meta(path).get("id") == thread or Path(path).name.endswith(f"-{thread}.jsonl")),
                    None) or thread_rollout(thread)

    groups: dict[str, list[str]] = {}
    for path in rollouts:
        groups.setdefault(origin.root_of(path, find_thread), []).append(path)

    def session(root: str | None, own: bool, handle: str | None = None) -> dict:
        members = groups.pop(root, []) if root else []
        path = root
        if path and not own:
            if path not in markers:
                path = marker_paths.get(os.path.realpath(path), path)
            handle = markers.get(path)
        info = origin.describe(root, handle, held, system, now) if root and not own else {
            "kind": None, "origin": None, "origin_unknown": False, "process": None, "stale": False, "last_prompt": None,
            "cwd": rollout_cwd(root) if root else None}
        return {"rollout": path, "rollouts": members or ([root] if root else []), "handle": handle, "outside_orca": handle is None,
                "own": own, **info, "worktree": info["cwd"], "auto_wait": bool(
                    not own and handle is None and info["kind"] != "interactive" and not info["stale"])}

    sessions: list[dict] = []
    own_rollout = None
    if error.code == "update_deferred_active_session":
        handle = handle_in(environ)
        handle = handle if isinstance(handle, str) and HANDLE.fullmatch(handle) else None
        thread = next((environ[name] for name in CODEX_TURN_ENV if environ.get(name)), None)
        own_rollout = next((path for path in rollouts if thread and Path(path).name.endswith(f"-{thread}.jsonl")), None)
        own_rollout = own_rollout or next((path for path, owner in markers.items() if handle and owner == handle), None)
        own_rollout = own_rollout or thread_rollout(thread)
        sessions.append(session(own_rollout, True, handle))
    for root in list(groups):
        sessions.append(session(root, False))
    return sessions
