from __future__ import annotations

from refresh_core import is_herdr, shown_terminal

CHOICES = ("wait", "interrupt", "end", "keep", "skip")
STALE_REASON = "stale_session"
REASONS = ("dialog_open", "input_not_restorable", "reload_needs_force", "orchestration_mail_pending", "state_unreadable")
CODEX_INSTALL = "codex_install"
CODEX_FLAGS = ("outside_orca", "own_session", "origin_unknown", "stale")
OPTIONAL_KEYS = ("origin", "last_prompt", "app")
QUESTION_KEYS = ("id", "terminal", "host", "worktree", "title", "reason", "background", "options")
COMMAND_NAMES = {"reload": "/reload-plugins", "compact": "/compact", "clear": "/clear"}


def command_list(actions: list[str]) -> str:
    return " and ".join(COMMAND_NAMES.get(action, action) for action in actions) or "the planned commands"


def end_effect(entry: dict) -> str:
    """What the `end` answer does to a busy session, in one English sentence built from the entry."""
    effect = "Press Esc once to stop the current turn"
    effect += "; the Esc declines the open prompt. " if entry["ask"] == "dialog_open" else ". "
    effect += ("Once the turn stops within 15 seconds, send /exit and confirm the process ended. The session is never resumed and "
               "gets no continue prompt, and it ends `skipped` with `ended_by_user`. When the turn does not stop or the process does "
               "not end, nothing more is sent and the session is `failed`.")
    if entry.get("background") is not False:
        effect += " Ending the session stops any background task, subagent, or monitor it still owes."
    return effect


def options_for(entry: dict) -> list[dict]:
    """The answers to a question and what each would do, in one English sentence built from the entry; a stale session also
    gets `end`."""
    commands = command_list(entry.get("actions") or [])
    reason, background = entry["ask"], entry.get("background")
    if reason == "input_not_restorable" or entry.get("input_unrestorable"):
        wait = (f"Nothing is typed now. The helper sends {commands} once the input line is empty or holds text it can restore "
                "exactly, and skips the session when the line does not change within six hours.")
    else:
        wait = f"Nothing is typed now. The helper sends {commands} once the session is idle, after the usual checks."
    stop = "Press Esc once to stop the current turn"
    stop += "; the Esc declines the open prompt. " if reason == "dialog_open" else ". "
    if background is False:
        then = "Then exit and resume the session, which loads the new plugins and instructions without compaction, "
    else:
        then = (f"The session may still owe a background task, subagent, or monitor, so it is not exited. Then send {commands}, "
                "which Claude Code may refuse if MCP tools changed; --force is never used, ")
    interrupt = (f"{stop}{then}and ask it to continue the work it was doing. "
                 "When the turn does not stop within 15 seconds, nothing more is sent.")
    options = [{"choice": "wait", "effect": wait}, {"choice": "interrupt", "effect": interrupt}]
    if entry.get("stale") and entry.get("process"):
        options.append({"choice": "end", "effect": end_effect(entry)})
    return [*options, {"choice": "skip", "effect": "Nothing is sent to this session."}]


def question_record(question_id: str, entry: dict) -> dict:
    """The saved question for one session that ended its pass as `awaiting_answer`; `handle` stays in the run state only."""
    return {"id": question_id, "handle": entry["handle"], "terminal": f"…{entry['handle'][-6:]}", "host": entry["host"],
            "worktree": entry.get("worktree"), "title": entry.get("title"), "reason": entry["ask"],
            "background": entry.get("background"), "options": options_for(entry), "answer": None,
            "session": entry.get("asked_transcript"), "input_unrestorable": bool(entry.get("input_unrestorable")),
            "stale": bool(entry.get("stale")), "last_prompt": entry.get("last_prompt"), "process": entry.get("process")}


def side_question_record(question_id: str, entry: dict) -> dict:
    """The saved question for a stale session whose refresh commands are already queued, or that is refreshed after its turn
    without being asked: `end` or `keep`, and the refresh never waits for the answer."""
    entry = {**entry, "ask": STALE_REASON}
    keep = {"choice": "keep", "effect": "Nothing changes: the refresh stays as it was and the session keeps running."}
    return {"id": question_id, "handle": entry["handle"], "terminal": f"…{entry['handle'][-6:]}", "host": entry["host"],
            "worktree": entry.get("worktree"), "title": entry.get("title"), "reason": STALE_REASON, "background": entry.get("background"),
            "options": [{"choice": "end", "effect": end_effect(entry)}, keep], "answer": None, "session": entry.get("queue_transcript") or entry.get("asked_transcript"),
            "input_unrestorable": False, "stale": True, "last_prompt": entry.get("last_prompt"), "process": entry.get("process"),
            "queued": bool(entry.get("queued"))}


def serves_install(question: dict) -> bool:
    """True when the question's answer also decides the Codex install."""
    return CODEX_INSTALL in (question.get("reasons") or [question.get("reason")])


def codex_options(session: dict) -> list[dict]:
    """The answers to a Codex install question. The session running the skill gets `wait` and `skip` only, and a session
    outside Orca or in Herdr no `interrupt`, because the script sends no Esc there. `end` goes to a stale session that is not the one running the
    skill, and only when the one live process that holds the rollout was found."""
    subject = "this session" if session["own"] else "the session"
    options = [{"choice": "wait", "effect": (
        f"Nothing is sent now. The helper installs the Codex update once {subject} and every other session answered wait has "
        "ended its turn, then resumes the Codex sessions on replaced plugin folders, within six hours.")}]
    herdr = is_herdr(session["handle"])
    if not (session["own"] or session["outside_orca"] or herdr):
        options.append({"choice": "interrupt", "effect": (
            "Once every session answered wait has ended its turn, press Esc once in the session and confirm its turn aborted, install the "
            "Codex update, resume the session, and ask it to continue the work it was doing. When no turn abort is recorded within "
            "15 seconds, nothing more is sent to it and the update waits for its turn to end.")})
    if session.get("stale") and not session["own"] and not herdr and session.get("process"):
        options.append({"choice": "end", "effect": (
            "Once every session answered wait has ended its turn, press Esc once in the session, confirm its turn aborted, send /exit, "
            "and confirm the process ended; it is never resumed and gets no continue prompt, and the install counts it idle. "
            "When the abort or the exit is not confirmed, nothing more is sent to it and the update waits for its turn to end."
            if session["handle"] else
            "Once every session answered wait has ended its turn, send a termination signal to this run's process only, after "
            "checking again that it still holds this rollout, and confirm it ended; its origin session is left untouched, and "
            "the install counts the run idle. When the process does not end, the update waits for its turn to end.")})
    return [*options, {"choice": "skip", "effect": "No Codex update this run; nothing is sent to any Codex session."}]


def codex_question_record(question_id: str, session: dict) -> dict:
    """The saved question for one busy Codex session that holds back the Codex install; `handle`, `rollout`, `rollouts`, and
    `process` stay in the run state only."""
    handle = session["handle"]
    return {"id": question_id, "handle": handle, "terminal": shown_terminal(handle) if handle else None, "host": "codex",
            "worktree": session.get("worktree"), "title": None, "reason": CODEX_INSTALL, "reasons": [CODEX_INSTALL], "background": None,
            "options": codex_options(session), "answer": None, "rollout": session.get("rollout"),
            "rollouts": session.get("rollouts") or [], "process": session.get("process"),
            "outside_orca": session["outside_orca"], "own_session": session["own"], "stale": bool(session.get("stale")),
            "origin": origin_view(session.get("origin")), "origin_unknown": bool(session.get("origin_unknown")),
            "last_prompt": session.get("last_prompt"), **({"app": "herdr"} if is_herdr(handle) else {})}


def origin_view(origin: dict | None) -> dict | None:
    return {"terminal": shown_terminal(origin["handle"]), "host": origin["host"], "via": origin["via"]} if origin else None


def merge_reasons(state: dict, entries: list[dict]) -> None:
    """Add the refresh reason of each session that ended its pass `awaiting_answer` to the question the run already asked
    that session, so one session is asked at most once per run and its one answer decides both."""
    for entry in entries:
        question = next((item for item in state.get("questions", {}).values() if item.get("handle") == entry["handle"]), None)
        if entry["status"] == "awaiting_answer" and entry.get("handled") and entry.get("ask") and question and not question.get("answer"):
            question["reasons"] = [*dict.fromkeys([*(question.get("reasons") or [question["reason"]]), entry["ask"]])]


def reuse_answers(state: dict, entries: list[dict]) -> None:
    """Give each entry that ends its pass `awaiting_answer` for a session this run already asked the saved answer instead of
    a second question: `skip` skips it, any other answer waits for the session to go idle. An entry whose question is still
    open joins it (`handled`)."""
    for entry in entries:
        question = next((item for item in state.get("questions", {}).values() if item.get("handle") == entry["handle"]), None)
        if entry["status"] != "awaiting_answer" or entry.get("handled") or not question:
            continue
        if not question.get("answer"):
            entry["handled"] = True
        elif question["answer"] == "skip":
            entry.update(status="skipped", detail="skipped_by_user", actions=[])
        else:
            entry.update(status="deferred", detail="waiting_for_idle", keep_unrestorable_input=bool(entry.get("input_unrestorable")))


def question_view(question: dict) -> dict:
    view = {key: question.get(key) for key in QUESTION_KEYS}
    view.update({key: True for key in CODEX_FLAGS if question.get(key)})
    view.update({key: question[key] for key in OPTIONAL_KEYS if question.get(key)})
    if len(question.get("reasons") or []) > 1:
        view["reasons"] = question["reasons"]
    return {**view, "answer": question.get("answer")} if question.get("answer") else view
