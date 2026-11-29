from __future__ import annotations

import time
from pathlib import Path
from typing import Callable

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


def end_orca_session(orca: Orca, item: dict, mark: Callable[[str], None], sleep: Callable[[float], None],
                     system: processes.ProcessOs | None) -> tuple[str, str]:
    """End an Orca Codex session the user chose to end, and return its (status, detail): one Esc and a confirmed turn end, then
    `/exit` and a confirmed process end. The session is never resumed and gets no continue prompt. Anything not confirmed
    stops the sequence with nothing more sent."""
    handle, path = item["handle"], Path(item["rollout"])
    live = {terminal.get("handle"): terminal for terminal in orca.terminals()}
    if driver.terminal_gone({"handle": handle, "host": "codex"}, live):
        return "failed", "terminal_gone"
    if (driver.read_marker(handle) or {}).get("transcript_path") != item["rollout"]:
        return "failed", "session_replaced"
    process = processes.find_session_process(handle, system, "codex")
    if process is None:
        return "failed", "session_process_unavailable"
    if turn_open(path):
        orca.keys(handle, interrupts.ESCAPE_KEY)
        mark("esc_sent")
        deadline = time.time() + interrupts.INTERRUPT_SECONDS
        while turn_open(path) and time.time() < deadline:
            sleep(driver.POLL_SECONDS)
        if turn_open(path):
            return "failed", "interrupt_unconfirmed"
    mark("exit_sent")
    orca.send(handle, "/exit")
    if not resume.wait_for(lambda: resume.process_state(handle, process.pid, system, "codex") == "ended", resume.EXIT_TIMEOUT, sleep):
        return "failed", "exit_timeout"
    return ENDED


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
