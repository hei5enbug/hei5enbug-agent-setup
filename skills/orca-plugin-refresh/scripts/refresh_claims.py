from __future__ import annotations

import json
import os
from contextlib import contextmanager
from typing import Callable, Iterator, Sequence

from refresh_core import RefreshError, exclusive, plugin_state_path, save_json
from refresh_process import process_started_at

CLAIMS_WAIT_SECONDS = 10.0
START_TOLERANCE_SECONDS = 2.0
START_TICK_SECONDS = 0.01
TRANSIENT = frozenset({"already_running", "session_claimed", "agent_blocked", "herdr_send_stopped"})
CURRENT_RUN: dict[str, str | None] = {"id": None}
IDENTITY: dict = {}
PINNED: dict[str, int] = {}


def use_run(run_id: str) -> None:
    """Name the run this process works for; each claim it writes records it."""
    CURRENT_RUN["id"] = run_id


def me() -> dict:
    pid = os.getpid()
    if IDENTITY.get("pid") != pid:
        IDENTITY.clear()
        IDENTITY.update(pid=pid, started=process_started_at(pid))
    return dict(IDENTITY)


def alive(record: dict) -> bool:
    """True while the process that wrote the claim still runs: its pid exists and still started when the claim says."""
    pid = record.get("pid")
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    started = record.get("started")
    if started is None:
        return True
    actual = process_started_at(pid)
    return actual is not None and abs(actual - started) < START_TOLERANCE_SECONDS


def same_start(first: float | None, second: float | None) -> bool:
    """True when two samples of one process's start time agree to within one clock tick, which absorbs the skew of the
    two clocks a start time is computed from."""
    if first is None or second is None:
        return first is second
    return abs(first - second) < START_TICK_SECONDS


def mine(record: dict | None) -> bool:
    identity = me()
    return bool(record) and record.get("pid") == identity["pid"] and same_start(record.get("started"), identity["started"])


def claims_path():
    return plugin_state_path() / "orca-plugin-refresh" / "claims.json"


def read(*, strict: bool = False) -> dict[str, dict]:
    try:
        payload = json.loads(claims_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        if strict:
            raise RefreshError("session_claim_unavailable", "The session claims could not be read.") from error
        return {}
    if strict and (not isinstance(payload, dict) or any(not isinstance(record, dict) for record in payload.values())):
        raise RefreshError("session_claim_unavailable", "The session claims could not be read.")
    return {handle: record for handle, record in payload.items() if isinstance(record, dict)} if isinstance(payload, dict) else {}


def holder(handle: str, *, strict: bool = False) -> dict | None:
    """The claim another running process holds on the session, else None."""
    record = (read(strict=True) if strict else read()).get(handle)
    return record if record and not mine(record) and alive(record) else None


def write(records: dict[str, dict]) -> None:
    save_json(claims_path(), {handle: record for handle, record in records.items() if mine(record) or alive(record)})


def take(handle: str, *, strict: bool = False) -> bool:
    """Claim the session for this process; False while another running process holds it."""
    if mine((read(strict=True) if strict else read()).get(handle)):
        return True
    with exclusive("claims", wait_seconds=CLAIMS_WAIT_SECONDS):
        records = read(strict=True) if strict else read()
        record = records.get(handle)
        if record and not mine(record) and alive(record):
            return False
        records[handle] = {**me(), "run_id": CURRENT_RUN["id"]}
        write(records)
    return True


def release(handle: str) -> None:
    if not mine(read().get(handle)):
        return
    with exclusive("claims", wait_seconds=CLAIMS_WAIT_SECONDS):
        records = read()
        if mine(records.get(handle)):
            del records[handle]
            write(records)


def transfer(handle: str, pid: int) -> None:
    """Give this process's claim to the helper process `pid`, so the session stays claimed across the handoff."""
    if not mine(read().get(handle)):
        return
    with exclusive("claims", wait_seconds=CLAIMS_WAIT_SECONDS):
        records = read()
        record = records.get(handle)
        if not mine(record):
            return
        started = process_started_at(pid)
        if started is None:
            del records[handle]
        else:
            records[handle] = {**record, "pid": pid, "started": started}
        write(records)


def refuse(handle: str) -> None:
    """The write boundary's last check: nothing is typed into a session another running process has claimed."""
    if holder(handle):
        raise RefreshError("session_claimed", "Another process is working in this session.")


def open_sequence(entry: dict) -> bool:
    """True while the entry still has keys in flight to confirm: a command sent, held input, or queued commands."""
    return entry.get("status") in ("sent", "restoring") or bool(entry.get("input_held") or entry.get("queued"))


def sweep(entries: Sequence[dict]) -> None:
    """Give up the claim of each entry whose sequence ended, unless a caller pinned the session for a longer one."""
    for entry in entries:
        if not open_sequence(entry) and not PINNED.get(entry["handle"]):
            release(entry["handle"])


@contextmanager
def pinned(handle: str, keep: Callable[[], bool] | None = None, *, strict: bool = False) -> Iterator[None]:
    """Claim the session for the whole block, whatever the loops inside it release. The claim is given up at the end
    unless `keep()` says a sequence is still open."""
    if not (take(handle, strict=True) if strict else take(handle)):
        raise RefreshError("session_claimed", "Another process is working in this session.")
    PINNED[handle] = PINNED.get(handle, 0) + 1
    try:
        yield
    finally:
        PINNED[handle] -= 1
        if PINNED[handle] <= 0:
            PINNED.pop(handle, None)
            if not (keep and keep()):
                release(handle)
