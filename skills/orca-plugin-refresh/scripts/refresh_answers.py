from __future__ import annotations

from typing import Callable, Sequence

from refresh_core import RefreshError
from refresh_end import end_entry
from refresh_interrupt import interrupt_apply
from refresh_orca import Orca
from refresh_process import ProcessOs
from refresh_questions import CHOICES, serves_install
from refresh_sessions import plan_sessions, read_marker
from refresh_stale import resume_wait


def parse_answers(answers: Sequence[str]) -> list[tuple[str, str]]:
    parsed = []
    for item in answers:
        question_id, _, choice = item.partition("=")
        if not question_id or choice not in CHOICES:
            raise RefreshError("answer_invalid", "Give each answer as <question id>=<wait|interrupt|end|keep|skip>.")
        parsed.append((question_id, choice))
    return parsed


def decided_entry(orca: Orca, state: dict, question: dict, choice: str, system: ProcessOs | None, sleep: Callable[[float], None]) -> dict:
    """Carry out one answer on the session its question named; the entry holds the result."""
    handle = question["handle"]
    result = {"handle": handle, "host": question["host"], "title": question.get("title"), "worktree": question.get("worktree"),
              "initiator": False, "actions": [], "status": "skipped", "detail": "skipped_by_user"}
    if choice == "skip":
        return result
    if choice == "end":
        return end_entry(orca, {**result, "process": question.get("process"), "queued": bool(question.get("queued"))},
                         question.get("session"), sleep, system)
    planned = plan_sessions(orca, state, state.get("compact_mode", "auto"), [handle])
    if not planned:
        return {**result, "detail": "terminal_gone"}
    entry = planned[0]
    if choice == "wait" and question.get("stale"):
        resume_wait(entry)
    if entry["status"] != "pending":
        return entry
    if choice == "wait":
        entry.update(status="deferred", detail="waiting_for_idle", keep_unrestorable_input=(
            question["reason"] == "input_not_restorable" or bool(question.get("input_unrestorable"))))
    elif "session" in question and question["session"] != (read_marker(handle) or {}).get("transcript_path"):
        entry.update(status="failed", detail="session_replaced", actions=[])
    else:
        interrupt_apply(orca, entry, state, system, sleep)
    return entry


def checked_answers(known: dict, parsed: list[tuple[str, str]]) -> None:
    """Each answer must be one of the options saved on its own question; a question saved without options offers the three
    ordinary answers."""
    for question_id, choice in parsed:
        offered = [option["choice"] for option in known.get(question_id, {}).get("options") or []] or ["wait", "interrupt", "skip"]
        if question_id in known and choice not in offered:
            raise RefreshError("answer_invalid", f"Question {question_id} does not offer {choice}.")


def checked_codex_answers(known: dict, parsed: list[tuple[str, str]]) -> None:
    """Each Codex answer must be one the question offers, and every unanswered Codex question needs its answer in the same call."""
    if "skip" not in {choice for _, choice in parsed} and any(not known[question_id].get("rollout") for question_id, _ in parsed):
        raise RefreshError("rollout_unknown", "The Codex rollout of a session is unknown, so it is unknown when its turn ends; answer skip, or run the update again from a session whose rollout is known.")
    open_ids = {key for key, item in known.items() if serves_install(item) and not item.get("answer")}
    if open_ids - {question_id for question_id, _ in parsed}:
        raise RefreshError("answers_incomplete", "Answer every Codex install question in the same decide call.")
