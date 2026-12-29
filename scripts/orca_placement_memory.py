"""Read the memory of Orca session targets within the placement hook's deadline."""

from __future__ import annotations

import json
import shlex
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

import herdr_machines
import hook_runtime
import session_memory
from parallel_limit import memory_threshold_mb

MIB = 1024 * 1024
MAX_CHILDREN = 8
HERDR_SECONDS = 1
BLOCKED_TASK_GUIDANCE = "Report only the blocked task and continue independent work. Do not poll memory."


def _read(commands: dict[str, list[str]], cutoff: float) -> dict[str, dict]:
    pending = list(commands.items())
    running = {}
    results = {}
    while pending or running:
        for key, (process, output) in list(running.items()):
            if process.poll() is None:
                continue
            if process.returncode == 0:
                try:
                    output.seek(0)
                    payload = json.load(output)
                    if isinstance(payload, dict) and payload.get("ok") is not False and isinstance(payload.get("result"), dict):
                        results[key] = payload["result"]
                except (OSError, ValueError):
                    pass
            output.close()
            del running[key]
        if time.monotonic() >= cutoff:
            break
        while pending and len(running) < MAX_CHILDREN and time.monotonic() < cutoff:
            key, command = pending.pop(0)
            try:
                output = tempfile.TemporaryFile(mode="w+")
            except OSError:
                continue
            try:
                process = subprocess.Popen(command, stdout=output, stderr=subprocess.DEVNULL, text=True)
            except OSError:
                output.close()
                continue
            running[key] = (process, output)
        if running:
            time.sleep(min(0.01, max(0, cutoff - time.monotonic())))
    for process, output in running.values():
        try:
            process.kill()
        except OSError:
            pass
        output.close()
    reap_by = time.monotonic() + 0.05
    for process, _ in running.values():
        try:
            process.wait(timeout=max(0, reap_by - time.monotonic()))
        except subprocess.TimeoutExpired:
            pass
    return results


def _environments(result: dict) -> list[dict]:
    rows = result.get("environments")
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)
            and isinstance(row.get("id"), str) and row["id"]
            and isinstance(row.get("name"), str) and row["name"]]


def _available(result: dict) -> int | None:
    host = result.get("host")
    value = host.get("availableMemory") if isinstance(host, dict) else None
    return value // MIB if type(value) is int and value >= 0 else None


def _herdr_text(rooms: list[tuple[str, int]]) -> str:
    names = ", ".join(f"{name} ({amount} MB)" for name, amount in rooms)
    return (f" Herdr machines with room: {names}. Start the session there now without asking: "
            f"`hc run --bg --on {shlex.quote(rooms[0][0])} --cwd <folder on that machine> <host command>`.")


def memory_reason(targets: list[tuple[str, str]], local_reason: str) -> str | None:
    """Return the denial for insufficient target memory, or None when the start may proceed."""
    threshold = memory_threshold_mb()
    if not threshold:
        return None
    local = session_memory.available_mb() if any(kind == "local" for kind, _ in targets) else None
    low_local = local is not None and local < threshold
    paired = {value for kind, value in targets if kind == "environment"}
    runtimes = {value for kind, value in targets if kind == "runtime"}
    if not paired and not runtimes and not low_local:
        return None
    remaining = hook_runtime.remaining()
    cutoff = time.monotonic() + max(0, (remaining if remaining is not None else 2.5) - 0.5)
    if not low_local:
        return _paired_reason(targets, local_reason, threshold, None, cutoff)
    with ThreadPoolExecutor(max_workers=1) as pool:
        herdr = pool.submit(herdr_machines.with_room, threshold, HERDR_SECONDS)
        reason = _paired_reason(targets, local_reason, threshold, local, cutoff)
        rooms = herdr.result()
    if not rooms:
        return reason
    paired = reason if "Paired environments with room" in reason else (
        f"Blocked: {local} MB of memory is available locally, below the {threshold} MB threshold.")
    return paired + _herdr_text(rooms)


def _paired_reason(targets: list[tuple[str, str]], local_reason: str, threshold: int, local: int | None, cutoff: float) -> str | None:
    """The denial with the paired environments that have room; `local` is the short local memory, or None."""
    low_local = local is not None
    paired = {value for kind, value in targets if kind == "environment"}
    runtimes = {value for kind, value in targets if kind == "runtime"}
    rows = []
    if runtimes or low_local:
        listing = _read({"list": ["orca", "environment", "list", "--json"]}, cutoff)
        rows = _environments(listing.get("list", {}))
    resolved = {}
    for value in paired:
        match = next((row for row in rows if value in (row["id"], row["name"])), None)
        resolved[value] = (match["id"], match["name"]) if match else (value, value)
    for value in runtimes:
        match = next((row for row in rows if row.get("runtimeId") == value), None)
        if match:
            resolved[value] = (match["id"], match["name"])
    if low_local:
        for row in rows:
            resolved.setdefault(row["id"], (row["id"], row["name"]))
    commands = {identifier: ["orca", "diagnostics", "memory", "--environment", identifier, "--json"]
                for identifier, _ in resolved.values()}
    results = _read(commands, cutoff)
    readings = {key: _available(result) for key, result in results.items()}
    if low_local:
        alternatives = [(row["name"], readings.get(row["id"])) for row in rows]
        alternatives = [(name, amount) for name, amount in alternatives if amount is not None and amount >= threshold]
        if alternatives:
            alternatives.sort(key=lambda item: (-item[1], item[0]))
            names = ", ".join(f"{name} ({amount} MB)" for name, amount in alternatives)
            name = alternatives[0][0].replace('\\', '\\\\').replace('"', '\\"').replace('$', '\\$').replace('`', '\\`')
            return (f"Blocked: {local} MB of memory is available locally, below the {threshold} MB threshold. "
                    f"Paired environments with room: {names}. Start the session there now without asking: "
                    f'`orca orchestration worker-start ... --on "{name}"` for a Run worker, or '
                    f'`--environment "{name}"` for other Orca commands.')
        return local_reason.format(available=local, threshold=threshold)
    for kind, value in targets:
        if kind not in {"environment", "runtime"} or value not in resolved:
            continue
        identifier, name = resolved[value]
        amount = readings.get(identifier)
        if amount is not None and amount < threshold:
            return (f"Blocked: {name} has {amount} MB of memory available, below the {threshold} MB threshold. "
                    f"{BLOCKED_TASK_GUIDANCE}")
    return None
