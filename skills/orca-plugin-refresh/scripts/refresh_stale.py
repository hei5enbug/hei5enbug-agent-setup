from __future__ import annotations

import time
from typing import Sequence

import refresh_origin as origins
import refresh_process as processes
import refresh_sessions as driver
from refresh_core import RefreshError, load_run, update_run
from refresh_handoff import public
from refresh_host_record import background_pending, record_state
from refresh_questions import STALE_REASON, question_record, side_question_record


CHECK_SECONDS = 60.0


def clock() -> float:
    return time.time()


def prompt_time(entry: dict, system: processes.ProcessOs | None) -> tuple[float | None, str]:
    """The time and its basis that judge a session's age: its last prompt record, else the start of its process."""
    at = origins.last_prompt_at((driver.read_marker(entry["handle"]) or {}).get("transcript_path"), entry["host"])
    if at is not None:
        return at, "last_prompt"
    try:
        process = processes.find_session_process(entry["handle"], system, entry["host"])
        return ((system or processes.ProcessOs()).started_at(process.pid) if process else None), "origin_process_start"
    except RefreshError:
        return None, "origin_process_start"


def stale_view(entry: dict, system: processes.ProcessOs | None, now: float) -> dict | None:
    """The last-prompt facts of a busy session other than the one running the skill whose last prompt is more than 24 hours
    old; None for any other session."""
    if entry.get("initiator") or record_state(entry["host"], (driver.read_marker(entry["handle"]) or {}).get("transcript_path"), detailed=True) != "busy":
        return None
    at, basis = prompt_time(entry, system)
    if at is None or now - at <= origins.STALE_SECONDS:
        return None
    return {"at": origins.iso(at), "age_hours": round((now - at) / 3600, 1), "basis": basis}


def askable(entry: dict) -> bool:
    """True for an entry the pass has not handed anywhere yet: pending, or a Codex session on a replaced plugin folder."""
    return not entry.get("handled") and (entry["status"] == "pending" or (
        entry["host"] == "codex" and (entry["status"], entry.get("detail")) == ("skipped", "codex_plugin_folder_replaced")))


def mark(entries: Sequence[dict], system: processes.ProcessOs | None = None) -> None:
    """Before anything is sent or queued: record the staleness of each busy session. A Codex session takes no queued command,
    so it is asked at once; a Claude Code session is asked by `settle` once the ordinary path decided whether it can queue."""
    now = clock()
    for entry in entries:
        view = stale_view(entry, system, now) if askable(entry) else None
        if view:
            entry.update(stale=True, last_prompt=view)
            if entry["host"] == "codex":
                driver.ask(entry, STALE_REASON)


def settle(entries: Sequence[dict]) -> None:
    """After the ordinary path ran: a stale Claude Code session that could not queue its commands is asked. One that queued
    them, or asked for one of the five reasons, is left to its own question."""
    for entry in entries:
        if (entry.get("stale") and entry["host"] == "claude" and not entry.get("queued") and not entry.get("handled")
                and entry["status"] in ("pending", "deferred")):
            driver.ask(entry, STALE_REASON)


def question_for(state: dict, handle: str) -> bool:
    return any(item.get("handle") == handle for item in state.get("questions", {}).values())


def add_side_questions(state: dict, entries: Sequence[dict]) -> list[dict]:
    """Save one `end` or `keep` question for each stale session whose commands were queued without a question; the refresh
    never waits for its answer."""
    created = []
    for entry in entries:
        if not (entry.get("stale") and entry["status"] == "deferred" and entry.get("queued") and not entry.get("handled")
                and not question_for(state, entry["handle"])):
            continue
        entry["background"] = background_pending(entry.get("queue_transcript"))
        state["question_seq"] = state.get("question_seq", 0) + 1
        record = state.setdefault("questions", {})[f"q{state['question_seq']}"] = side_question_record(f"q{state['question_seq']}", entry)
        created.append(record)
    return created


def ask_deferred(run_id: str, entry: dict, system: processes.ProcessOs | None = None) -> bool:
    """The helper's check on each pass: a busy session that became stale while deferred, and was not asked in this run, gets
    its question saved in the run state. True when the entry now waits for its answer."""
    if entry["status"] != "pending" or entry.get("queued") or not askable(entry):
        return False
    now = clock()
    if now - entry.get("stale_checked", now - CHECK_SECONDS) < CHECK_SECONDS or question_for(load_run(run_id), entry["handle"]):
        return False
    entry["stale_checked"] = now
    view = stale_view(entry, system, now)
    if view is None:
        return False
    asked: list[bool] = []

    def change(saved: dict) -> dict | None:
        if question_for(saved, entry["handle"]):
            return None
        entry.update(stale=True, last_prompt=view)
        driver.ask(entry, STALE_REASON)
        saved["question_seq"] = saved.get("question_seq", 0) + 1
        saved.setdefault("questions", {})[f"q{saved['question_seq']}"] = question_record(f"q{saved['question_seq']}", entry)
        saved["sessions"] = {**saved.get("sessions", {}), entry["handle"]: public(entry)}
        asked.append(True)
        return saved

    update_run(run_id, change)
    return bool(asked)


def resume_wait(entry: dict) -> None:
    """A Codex session on a replaced plugin folder that is asked while busy keeps its resume: answered `wait`, it is deferred
    with the remaining action `resume`, which the helper carries out once its turn ends."""
    if entry["host"] == "codex" and (entry["status"], entry.get("detail")) == ("skipped", "codex_plugin_folder_replaced"):
        entry.update(status="deferred", detail="busy", actions=["resume"])
