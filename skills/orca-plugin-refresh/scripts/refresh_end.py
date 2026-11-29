from __future__ import annotations

import time
from pathlib import Path
from typing import Callable

import refresh_claims as claims
import refresh_interrupt as interrupts
import refresh_origin as origins
import refresh_process as processes
import refresh_resume as resume
import refresh_sessions as driver
from refresh_core import RefreshError
from refresh_install import codex_home, rollout_idle, rollout_last_record
from refresh_orca import Orca

ENDED = ("skipped", "ended_by_user")


def aborted(path: Path) -> bool:
    record = rollout_last_record(path)
    payload = record.get("payload") if record else None
    return isinstance(payload, dict) and payload.get("type") == "turn_aborted"


def turn_open(path: Path) -> bool:
    """True until the rollout's own records show its turn ended, however long ago it was written; False when unreadable."""
    try:
        return not rollout_idle(path)
    except OSError:
        return False


def turn_running(orca: Orca, item: dict, confirming: bool) -> bool:
    """True while the session's turn is in progress by its own record: a Codex rollout, or a Claude Code transcript, which
    stays running until it reads idle or owing."""
    if item.get("host", "codex") == "codex":
        return turn_open(Path(item["rollout"]))
    verdict = interrupts.turn_record({"host": "claude", "handle": item["handle"]})
    if verdict in ("idle", "owing"):
        return False
    return confirming or verdict == "busy" or not orca.idle(item["handle"])


def end_orca_session(orca: Orca, item: dict, mark: Callable[[str], None], sleep: Callable[[float], None],
                     system: processes.ProcessOs | None) -> tuple[str, str]:
    """End an Orca Codex or Claude Code session the user chose to end, and return its (status, detail): one Esc and a
    confirmed turn end, then `/exit` and a confirmed process end. The session is never resumed and gets no continue prompt.
    Anything not confirmed stops the sequence with nothing more sent."""
    handle, host = item["handle"], item.get("host", "codex")
    live = {terminal.get("handle"): terminal for terminal in orca.terminals()}
    if driver.terminal_gone({"handle": handle, "host": host}, live):
        return "failed", "terminal_gone"
    if (driver.read_marker(handle) or {}).get("transcript_path") != item["rollout"]:
        return "failed", "session_replaced"
    process = processes.find_session_process(handle, system, host)
    if process is None:
        return "failed", "session_process_unavailable"
    if turn_running(orca, item, False):
        orca.keys(handle, interrupts.ESCAPE_KEY)
        mark("esc_sent")
        deadline = time.time() + interrupts.INTERRUPT_SECONDS
        while turn_running(orca, item, True) and time.time() < deadline:
            sleep(driver.POLL_SECONDS)
        if turn_running(orca, item, True):
            return "failed", "interrupt_unconfirmed"
    mark("exit_sent")
    orca.send(handle, "/exit")
    if not resume.wait_for(lambda: resume.process_state(handle, process.pid, system, host) == "ended", resume.EXIT_TIMEOUT, sleep):
        return "failed", "exit_timeout"
    return ENDED


def end_entry(orca: Orca, entry: dict, session: str | None, sleep: Callable[[float], None], system: processes.ProcessOs | None) -> dict:
    """Carry out an `end` answer on a refresh entry with the session claimed from the Esc to the exit, and record the result."""
    item = {"handle": entry["handle"], "host": entry["host"], "rollout": session}
    try:
        with claims.pinned(entry["handle"]):
            status, detail = end_orca_session(orca, item, lambda state: None, sleep, system)
    except RefreshError as error:
        status, detail = "failed", error.code
    entry.update(status=status, detail=detail, actions=[], queued=[])
    return entry


def end_run_process(item: dict, mark: Callable[[str], None], sleep: Callable[[float], None],
                    system: processes.ProcessOs | None) -> tuple[str, str]:
    """End the one process of a run no Orca marker names, after checking again that it is the process recorded for the
    rollout, and leave the session that started the run untouched."""
    system = system or processes.ProcessOs()
    process = item["process"]
    if not origins.same_process(process, system, codex_home() / "sessions"):
        return "failed", "process_changed"
    mark("signal_sent")
    try:
        system.terminate(process["pid"])
    except ProcessLookupError:
        pass
    except OSError:
        return "failed", "signal_refused"

    def gone() -> bool:
        try:
            return all(pid != process["pid"] for pid, _ in system.list_processes())
        except RefreshError:
            return False

    return ENDED if resume.wait_for(gone, resume.EXIT_TIMEOUT, sleep) else ("failed", "exit_timeout")
