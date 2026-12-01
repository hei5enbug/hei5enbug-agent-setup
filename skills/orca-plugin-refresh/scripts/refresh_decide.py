from __future__ import annotations

import time
from typing import Callable, Sequence

import refresh_claims as claims
import refresh_codex_job as codex_job
import refresh_sessions as driver
from refresh_answers import checked_answers, checked_codex_answers, decided_entry, parse_answers
from refresh_core import RefreshError, load_run, now, update_run
from refresh_end import end_entry
from refresh_follow import IdleWaiters
from refresh_handoff import follow_item, hand_to_helper, handled, public
from refresh_interrupt import ESCAPE_KEY, INTERRUPT_SECONDS, turn_record
from refresh_orca import LazyOrca, Orca
from refresh_process import ProcessOs
from refresh_questions import question_view, serves_install


SKIPPED_BY_USER = ("skipped_by_user", "ended_by_user")


def held_elsewhere(state: dict, handle: str) -> bool:
    """True while the session is claimed by another running process or is an entry the run's helper holds."""
    return claims.holder(handle) is not None or handled(state, handle) in ("deferred", "queued_after_turn")


def take_answer(run_id: str, question_id: str, choice: str) -> None:
    """Record the answer under the run-state lock before anything is done for it, so one question is never answered twice."""
    def change(saved: dict) -> dict:
        question = saved["questions"][question_id]
        if question.get("answer"):
            raise RefreshError("question_unknown", "An answer names a question that this run did not ask or that is already answered with another choice.")
        question.update(answer=choice, answered_at=now())
        return saved

    update_run(run_id, change)


def withdraw_answer(run_id: str, question_id: str) -> None:
    def change(saved: dict) -> dict:
        saved["questions"][question_id].update(answer=None, answered_at=None)
        return saved

    update_run(run_id, change)


def command_decide(run_id: str, answers: Sequence[str], spawn: Callable[[str], int], system: ProcessOs | None,
                   sleep: Callable[[float], None], decide_codex: Callable[..., None], make_orca: Callable[[], Orca]) -> dict:
    """Carry out the user's answers to the questions of one run: `wait` hands the session to the helper, `skip` sends
    nothing, and `interrupt` presses Esc once and applies. Each question takes one answer. The answers to the Codex install
    questions are resolved together. Answers that type nothing are recorded first and never wait for the typing lock; a
    session another process has claimed gets its answer saved for the helper to carry out."""
    parsed = parse_answers(answers)
    claims.use_run(run_id)
    state = load_run(run_id)
    known = state.get("questions", {})
    if len({question_id for question_id, _ in parsed}) != len(parsed) or any(
            question_id not in known or (known[question_id].get("answer") or choice) != choice for question_id, choice in parsed):
        raise RefreshError("question_unknown", "An answer names a question that this run did not ask or that is already answered with another choice.")
    checked_answers(known, parsed)
    repeated = [(question_id, choice) for question_id, choice in parsed if known[question_id].get("answer")]
    parsed = [item for item in parsed if item not in repeated]
    codex = [(question_id, choice) for question_id, choice in parsed if serves_install(known[question_id])]
    parsed = [item for item in parsed if item not in codex]
    if codex:
        checked_codex_answers(known, codex)
    orca = LazyOrca(make_orca)
    entries = []
    mode, handed = state.get("compact_mode", "auto"), time.time()

    def save(question_id: str, choice: str, entry: dict, pending: bool) -> None:
        def change(saved: dict) -> dict:
            if entry["status"] == "deferred":
                handed_off, pid = hand_to_helper(saved, run_id, [follow_item(entry, mode, handed)], spawn, bool(saved.get("self")))
                if not handed_off:
                    entry.update(status="skipped", detail="helper_start_failed", actions=[], input_held=False)
                elif entry.get("queued") or entry.get("input_held"):
                    claims.transfer(entry["handle"], pid)
            if pending:
                saved.setdefault("pending_answers", {})[question_id] = {"handle": entry["handle"], "choice": choice, "saved_at": now(),
                                                                       "session": known[question_id].get("session"),
                                                                       "process": known[question_id].get("process")}
            saved["sessions"] = {**saved.get("sessions", {}), entry["handle"]: public(entry)}
            return saved

        update_run(run_id, change)

    for question_id, choice in sorted(parsed, key=lambda item: item[1] in ("interrupt", "end")):
        question = known[question_id]
        take_answer(run_id, question_id, choice)
        if choice == "keep":
            continue
        try:
            pending = choice != "wait" and held_elsewhere(load_run(run_id), question["handle"])
            saved_for_helper = pending and choice in ("interrupt", "end")
            entries.append(decided_entry(orca, state, question, "wait" if saved_for_helper else choice, system, sleep))
            if saved_for_helper and choice == "end" and entries[-1]["status"] != "deferred":
                pending = False
                entries[-1]["process"] = question.get("process")
                end_entry(orca, entries[-1], question.get("session"), sleep, system)
            pending = pending and (choice == "skip" or entries[-1]["status"] == "deferred")
            if pending and choice in ("interrupt", "end"):
                entries[-1]["detail"] = "answer_saved_for_helper"
            save(question_id, choice, entries[-1], pending)
        except BaseException:
            withdraw_answer(run_id, question_id)
            raise
    claims.sweep(entries)
    if codex:
        decide_codex(run_id, known, codex, orca, spawn, system, sleep)
    output = {"ok": all(entry["status"] in {"done", "deferred"} or entry.get("detail") in SKIPPED_BY_USER for entry in entries), "run_id": run_id,
              "sessions": [public(entry) for entry in entries],
              "questions": [question_view({**known[question_id], "answer": choice}) for question_id, choice in [*repeated, *parsed, *codex]]}
    if codex:
        saved = load_run(run_id)
        job = saved.get("codex_install") or {}
        output.update(codex_install=codex_job.job_view(job), **({"script": saved["script"]} if saved.get("script") else {}))
        ended = [item for item in job.get("ends", []) if item.get("state") in {"done", "failed"}]
        output["sessions"] = [*output["sessions"], *({"host": "codex", "status": item["status"], "detail": item["detail"],
                                                      **({"terminal": f"…{item['handle'][-6:]}"} if item.get("handle") else {})}
                                                     for item in ended)]
        output["ok"] = output["ok"] and job.get("status") in {"pending", "done", "skipped_by_user"} and all(
            item.get("detail") in SKIPPED_BY_USER for item in ended)
    return output


def apply_answer(orca: Orca, entry: dict, choice: str, waiters: IdleWaiters, session: str | None = None,
                 system: ProcessOs | None = None, sleep: Callable[[float], None] = time.sleep, process: dict | None = None) -> None:
    """Carry out one saved answer on the helper's own entry for the session, checked against the transcript and process the
    question named. An `interrupt` presses Esc once and fails the entry unless the turn record leaves busy within the limit."""
    if choice == "skip":
        waiters.cancel(entry["handle"])
        entry.update(status="skipped", detail="skipped_by_user", actions=[])
    elif choice == "end":
        waiters.cancel(entry["handle"])
        entry["process"] = process
        end_entry(orca, entry, session, sleep, system)
    elif choice == "interrupt":
        if session is not None and session != (driver.read_marker(entry["handle"]) or {}).get("transcript_path"):
            entry.update(status="failed", detail="session_replaced", actions=[])
            return
        verdict = turn_record(entry)
        if verdict == "busy" or (verdict is None and not orca.idle(entry["handle"])):
            orca.keys(entry["handle"], ESCAPE_KEY)
            deadline = time.time() + INTERRUPT_SECONDS
            while verdict not in ("idle", "owing"):
                if time.time() >= deadline:
                    entry.update(status="failed", detail="interrupt_unconfirmed", actions=[])
                    return
                sleep(driver.POLL_SECONDS)
                verdict = turn_record(entry)
            entry["compact_while_owing"] = True
        entry["owes_continue"] = True


def consume_answers(orca: Orca, run_id: str, active: list[dict], waiters: IdleWaiters, system: ProcessOs | None = None,
                    sleep: Callable[[float], None] = time.sleep) -> None:
    """Apply, once, each answer `decide` saved for a session this helper holds. An answer is marked consumed under the
    run-state lock before it is applied, so a later pass or another helper never applies it again; one that could not be
    applied because another process claimed the session is released for the next pass."""
    handles = {entry["handle"]: entry for entry in active}
    saved = load_run(run_id).get("pending_answers", {})
    if not any(item["handle"] in handles and not item.get("consumed_at") for item in saved.values()):
        return
    taken: list[tuple[str, dict]] = []

    def change(state: dict) -> dict | None:
        for question_id, item in state.get("pending_answers", {}).items():
            if item["handle"] in handles and not item.get("consumed_at"):
                item["consumed_at"] = now()
                taken.append((question_id, item))
        return state if taken else None

    update_run(run_id, change)
    for question_id, item in taken:
        try:
            apply_answer(orca, handles[item["handle"]], item["choice"], waiters, item.get("session"), system, sleep, item.get("process"))
        except RefreshError as error:
            if error.code not in claims.TRANSIENT:
                handles[item["handle"]].update(status="failed", detail=error.code, actions=[])
                continue
            unconsume(run_id, question_id)


def unconsume(run_id: str, question_id: str) -> None:
    def change(saved: dict) -> dict:
        saved["pending_answers"][question_id].pop("consumed_at", None)
        return saved

    update_run(run_id, change)
