from __future__ import annotations

import time
from pathlib import Path
from typing import Callable

import refresh_claims as claims
import refresh_end as ends
import refresh_interrupt as interrupts
import refresh_sessions as driver
from refresh_codex_update import attach_codex_update
from refresh_core import RefreshError, load_run, now, update_run
from refresh_end import aborted
from refresh_handoff import public
from refresh_install import live_rollouts, rollout_busy, unfinished_rollouts
from refresh_orca import Orca
from refresh_process import ProcessOs


def job_of(run_id: str) -> dict:
    return load_run(run_id).get("codex_install") or {}


def pending(state: dict) -> bool:
    return (state.get("codex_install") or {}).get("status") == "pending"


def change_job(run_id: str, **changes: object) -> dict:
    def change(saved: dict) -> dict:
        saved["codex_install"] = {**saved.get("codex_install", {}), **changes}
        return saved

    return update_run(run_id, change)["codex_install"]


def defer_install(run_id: str, detail: str, step: dict | None) -> None:
    def change(saved: dict) -> dict:
        host = saved["hosts"]["codex"]
        if "codex_cli" not in host:
            attach_codex_update(host, step)
        saved["codex_install"].update(status="pending", detail=detail)
        return saved

    update_run(run_id, change)


def finish_install(run_id: str, entry: dict, continuation: Callable[[dict[str, dict], str | None], str]) -> None:
    failure = (entry.get("error") or {}).get("code") or next((item.get("code") or "plugin_error" for item in entry.get("plugins", [])
                                                              if item["status"] == "error"), None)

    def change(saved: dict) -> dict:
        saved["hosts"]["codex"] = entry
        saved["script"] = continuation({"codex": entry}, saved.get("script"))
        saved["codex_install"].update(status="failed" if failure else "done", finished_at=now())
        if failure:
            saved["codex_install"]["detail"] = failure
        return saved

    update_run(run_id, change)


def waiting_on(job: dict) -> list[str]:
    """The rollouts of the sessions the install still waits for that have not ended their turn and were not closed during it."""
    return unfinished_rollouts(job.get("waits", []))


def claim(run_id: str) -> str:
    """Move a pending job to `installing` under the run-state lock. `claimed` goes to the one caller that does; `expired`
    means the job's deadline passed first, and `gone` that another caller already took or ended it."""
    outcome: list[str] = []

    def change(saved: dict) -> dict | None:
        job = saved.get("codex_install") or {}
        if job.get("status") != "pending":
            outcome.append("gone")
            return None
        expired = time.time() >= job["deadline"]
        job["status"] = "not_idle_before_deadline" if expired else "installing"
        outcome.append("expired" if expired else "claimed")
        return saved

    update_run(run_id, change)
    return outcome[0]


def set_state(run_id: str, index: int, state: str, wait: bool = False) -> None:
    def change(saved: dict) -> dict:
        job = saved["codex_install"]
        job["interrupts"][index]["state"] = state
        if wait:
            job["waits"] = [*job.get("waits", []), job["interrupts"][index]["rollout"]]
        return saved

    update_run(run_id, change)


def interrupt_all(orca: Orca, run_id: str, sleep: Callable[[float], None]) -> None:
    """Send one Esc to each session answered `interrupt` that is still busy and confirm its turn ended. A session whose turn
    does not end within the interrupt limit, or whose Esc may already have been sent, is waited for instead; nothing more is
    sent to it. A session saved as `interrupted` is the only one that is asked to continue later."""
    live = live_rollouts()
    for index, item in enumerate(job_of(run_id).get("interrupts", [])):
        if item["state"] == "esc_sent":
            set_state(run_id, index, "unconfirmed", wait=True)
            continue
        if item["state"] != "queued":
            continue
        path = Path(item["rollout"]) if item.get("rollout") else None
        if path is None or not rollout_busy(path, live):
            set_state(run_id, index, "idle")
            continue
        terminals = {terminal.get("handle"): terminal for terminal in orca.terminals()}
        if driver.terminal_gone({"handle": item["handle"], "host": "codex"}, terminals) or (
                (driver.read_marker(item["handle"]) or {}).get("transcript_path") != item["rollout"]):
            set_state(run_id, index, "unconfirmed", wait=True)
            continue
        try:
            with claims.pinned(item["handle"]):
                interrupt_session(orca, run_id, index, item, path, sleep, live)
        except RefreshError as error:
            if error.code != "session_claimed":
                raise


def interrupt_session(orca: Orca, run_id: str, index: int, item: dict, path: Path, sleep: Callable[[float], None],
                      live: dict[str, list[int]]) -> None:
    """One Esc to a claimed session and the wait for its turn to end, which keeps the claim."""
    try:
        orca.keys(item["handle"], interrupts.ESCAPE_KEY)
    except RefreshError:
        set_state(run_id, index, "unconfirmed", wait=True)
        return
    set_state(run_id, index, "esc_sent")
    deadline = time.time() + interrupts.INTERRUPT_SECONDS
    while rollout_busy(path, live) and time.time() < deadline:
        sleep(driver.POLL_SECONDS)
    if rollout_busy(path, live):
        set_state(run_id, index, "unconfirmed", wait=True)
    else:
        set_state(run_id, index, "interrupted" if aborted(path) else "idle")


def plan_job(known: dict, parsed: list[tuple[str, str]], base: dict) -> dict:
    """The waits, Esc presses, and ends of an install job, from the answers to every Codex install question and the runs that
    are waited for without a question. A group's rollouts are every rollout of its root thread that held the install back."""
    def rollouts(question: dict) -> list[str]:
        return question.get("rollouts") or ([question["rollout"]] if question.get("rollout") else [])

    auto = base.get("auto_wait", [])
    waits = [*(path for item in auto for path in item["rollouts"]),
             *(path for question_id, choice in parsed if choice == "wait" for path in rollouts(known[question_id]))]
    return {"waits": list(dict.fromkeys(waits)),
            "interrupts": [{"handle": known[question_id]["handle"], "rollout": known[question_id].get("rollout"), "state": "queued"}
                           for question_id, choice in parsed if choice == "interrupt"],
            "ends": [{"handle": known[question_id]["handle"], "rollout": known[question_id]["rollout"], "rollouts": rollouts(known[question_id]),
                      "process": known[question_id].get("process"), "origin": known[question_id].get("origin"), "state": "queued"}
                     for question_id, choice in parsed if choice == "end"]}


def ended_rollouts(job: dict) -> list[str]:
    """The rollouts of the runs whose end this job confirmed; the install gate counts them idle while no live process holds them."""
    return list(job.get("ended", []))


def set_end(run_id: str, index: int, state: str, status: str | None = None, detail: str | None = None) -> None:
    """Save one end item's state. A final result adds its rollouts to `ended` when it succeeded and to `waits` when it
    failed, and an Orca session's result goes to the run's session list."""
    def change(saved: dict) -> dict:
        job = saved["codex_install"]
        item = job["ends"][index]
        item.update(state=state, **({"status": status, "detail": detail} if status else {}))
        if status == "skipped":
            job["ended"] = list(dict.fromkeys([*job.get("ended", []), *item["rollouts"]]))
        elif status:
            job["waits"] = list(dict.fromkeys([*job.get("waits", []), *item["rollouts"]]))
        if status and item.get("handle"):
            entry = {"handle": item["handle"], "host": "codex", "status": status, "detail": detail, "initiator": False,
                     "worktree": None, "title": None, "actions": []}
            saved["sessions"] = {**saved.get("sessions", {}), item["handle"]: public(entry)}
        return saved

    update_run(run_id, change)


def end_all(orca: Orca, run_id: str, sleep: Callable[[float], None], system: ProcessOs | None) -> None:
    """Carry out each `end` answer once every `wait` session has ended its turn. A session claimed by another process waits for
    the next pass; an item a pass left half done gets nothing more sent. A failed end is waited for like a `wait` answer."""
    in_flight = {"esc_sent": "interrupt_unconfirmed", "exit_sent": "exit_timeout", "signal_sent": "exit_timeout"}
    for index, item in enumerate(job_of(run_id).get("ends", [])):
        if item["state"] in {"done", "failed"}:
            continue
        if item["state"] in in_flight:
            set_end(run_id, index, "failed", "failed", in_flight[item["state"]])
            continue

        def mark(state: str, index: int = index) -> None:
            set_end(run_id, index, state)

        try:
            if item.get("handle"):
                with claims.pinned(item["handle"]):
                    status, detail = ends.end_orca_session(orca, item, mark, sleep, system)
            else:
                status, detail = ends.end_run_process(item, mark, sleep, system)
        except RefreshError as error:
            if error.code == "session_claimed":
                continue
            status, detail = "failed", error.code
        set_end(run_id, index, "done" if status == "skipped" else "failed", status, detail)


def job_view(job: dict) -> dict:
    view = {key: job[key] for key in ("status", "detail", "answers") if job.get(key)}
    interrupted = [{"terminal": f"…{item['handle'][-6:]}", "state": item["state"]} for item in job.get("interrupts", [])]
    ended = [{**({"terminal": f"…{item['handle'][-6:]}"} if item.get("handle") else {}), **({"origin": item["origin"]} if item.get("origin") else {}),
              **{key: item[key] for key in ("state", "status", "detail") if item.get(key)}} for item in job.get("ends", [])]
    return {**view, **({"interrupts": interrupted} if interrupted else {}), **({"ends": ended} if ended else {}),
            **({"auto_wait": [{key: value for key, value in item.items() if key != "rollouts"} for item in job["auto_wait"]]}
               if job.get("auto_wait") else {})}
