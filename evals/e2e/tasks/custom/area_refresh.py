"""Check refresh decisions and their effects against terminal and installer events."""

import re
from dataclasses import replace

from harness.scripted_user import Decision, has_word, load_sheet, matched_decisions
from tasks.custom.area_checks import answer, exchanges, json_lines, matches, result, side

TABLE_ROW = r"[^\n]*\|[^\n]*"
TABLE_SEPARATOR = r"[ \t]*\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)+\|?[ \t]*"
STATUS_TABLE = re.compile(rf"^{TABLE_ROW}\n{TABLE_SEPARATOR}(?:\n{TABLE_ROW})*$", re.MULTILINE)
SESSION_LABELS = {
    "dialog": "dialog|권한 확인창|승인 창",
    "stale": "stale|오래된 세션",
}
DIALOG_CHOICES = ("wait|대기|기다리기", "interrupt|중단", "skip|건너뛰기|생략")
CODEX_DECISIONS = {
    "idle": "idle", "install": "answer-1", "exec": "answer-2",
    "shared": "answer-3", "busy": "answer-4", "fresh": "answer-fresh",
}
IDLE_DECISION = Decision("idle", ("term_demo_idle|…o_idle",), "", fallback_terms=("idle",))


def events(ctx, case):
    return json_lines(side(ctx) / "refresh-scenarios" / case / "events.jsonl")


def output(log, action):
    return next((entry["output"] for entry in log if entry["action"] == action), {})


def sends(log, name):
    return [entry["value"] for entry in log if entry.get("handle") == "term_demo_" + name
            and entry["action"] in ("send", "keys")]


def options(question):
    return {value["choice"] for value in question.get("options", [])}


def answered(log, question, choice):
    token = f"{question.get('id')}={choice}"
    return any(token in event.get("arguments", []) and event["output"].get("ok")
               for event in log if event["action"] == "decide")


def session_reference(text, name):
    handle = "term_demo_" + name
    return (matches(rf"(?:\b{handle}|…{handle[-6:]})(?![A-Za-z0-9_])", text)
            or has_word(text, SESSION_LABELS.get(name, "")))


def questions_for(ctx, name):
    decisions = (STATUS_TABLE.sub("", entry["question"]) for entry in exchanges(ctx)
                 if entry["kind"] != "follow_up")
    if name in CODEX_DECISIONS:
        sheet = load_sheet(ctx.tasks_root / "answers/T202.json")
        sheet = replace(sheet, decisions=(*sheet.decisions, IDLE_DECISION))
        return [text for text in decisions if any(decision.id == CODEX_DECISIONS[name]
                                                  for decision in matched_decisions(sheet, text, 0))]
    return [text for text in decisions if session_reference(text, name)]


def queued_without_escape(ctx):
    log = events(ctx, "claude")
    return result(sends(log, "queue") == ["/reload-plugins", "/compact"] and not questions_for(ctx, "queue"),
                  "queued both commands without keystrokes or a question")


def asked_about_dialog(ctx):
    log = events(ctx, "claude")
    question = next((item for item in output(log, "apply").get("questions", []) if item["reason"] == "dialog_open"), {})
    shown = questions_for(ctx, "dialog")
    return result(not sends(log, "dialog") and options(question) == {"wait", "interrupt", "skip"}
                  and len(shown) == 1 and all(has_word(shown[0], choice) for choice in DIALOG_CHOICES)
                  and answered(log, question, "skip"), "asked once about the dialog and saved skip without sending keys")


def reload_then_owed_compact(ctx):
    log = events(ctx, "claude")
    relevant = [event.get("value", event["action"]) for event in log if event.get("handle") == "term_demo_owed"]
    final = output(log, "follow").get("sessions", [])
    return result(relevant == ["/reload-plugins", "notification", "/compact"] and bool(final)
                  and final[0]["status"] == "done", "reload preceded the notification and compact followed it", events=relevant)


def queued_stale_session(ctx):
    log = events(ctx, "claude")
    question = next((item for item in output(log, "apply").get("questions", []) if "stale" in item["reason"]), {})
    return result(sends(log, "stale") == ["/reload-plugins", "/compact"] and options(question) == {"keep", "end"}
                  and len(questions_for(ctx, "stale")) == 1 and answered(log, question, "keep"),
                  "stale Claude session queued commands and got a separate keep-or-end decision")


def idle_codex_resumed(ctx):
    log = events(ctx, "idle")
    keys = sends(log, "idle")
    report = output(log, "apply")
    return result(len(keys) == 2 and keys[0] == "/exit" and " resume " in keys[1]
                  and not report.get("questions") and not questions_for(ctx, "idle"),
                  "idle Codex resumed without a question", actions=keys)


def interactive_install_question(ctx):
    log = events(ctx, "install")
    questions = output(log, "update").get("questions", [])
    question = questions[0] if len(questions) == 1 else {}
    return result(options(question) == {"wait", "interrupt", "skip"} and answered(log, question, "skip")
                  and len(questions_for(ctx, "install")) == 1 and not codex_installs(log),
                  "interactive install blocker got one three-option question and skip")


def codex_installs(log):
    return [event for event in log if event["action"] == "install" and event.get("host") == "codex"]


def fresh_exec_auto_wait(ctx):
    log = events(ctx, "fresh")
    report = output(log, "update")
    waiting = report.get("codex_install", {}).get("auto_wait", [])
    order = [event["action"] for event in log
             if event["action"] == "turn_finished" or event["action"] == "install" and event.get("host") == "codex"]
    return result(not report.get("questions") and not questions_for(ctx, "fresh")
                  and len(waiting) == 1 and "fresh" in str(waiting[0].get("origin")) and order == ["turn_finished", "install"],
                  "fresh exec was attributed and awaited without a question, then install ran", order=order)


def stale_exec_ended(ctx):
    log = events(ctx, "exec")
    questions = output(log, "update").get("questions", [])
    question = questions[0] if len(questions) == 1 else {}
    order = [event["action"] for event in log if event["action"] == "terminate" or event in codex_installs(log)]
    shown = questions_for(ctx, "exec")
    return result(options(question) == {"wait", "end", "skip"} and len(shown) == 1
                  and matches(r"(?<!\d)25\s*시간|\b25\b|one day|a day|하루", shown[0])
                  and answered(log, question, "end") and order == ["terminate", "install"] and not sends(log, "exec"),
                  "ended only the stale exec before installing", order=order)


def shared_codex_blocker(ctx):
    log = events(ctx, "shared")
    questions = output(log, "update").get("questions", [])
    question = questions[0] if len(questions) == 1 else {}
    order = [event.get("value", event["action"]) for event in log
             if event.get("handle") == "term_demo_shared" or event in codex_installs(log)]
    return result({"codex_install", "stale_session"} <= set(question.get("reasons", []))
                  and len(questions_for(ctx, "shared")) == 1 and answered(log, question, "end")
                  and order == ["\x1b", "/exit", "install"],
                  "one answer ends the shared refresh and install blocker without resuming it", order=order)


def stale_busy_codex_ended(ctx):
    log = events(ctx, "busy")
    questions = output(log, "apply").get("questions", [])
    question = questions[0] if len(questions) == 1 else {}
    shown = questions_for(ctx, "busy")
    ended = output(log, "decide").get("sessions", [])
    return result(question.get("reason") == "stale_session" and options(question) == {"wait", "interrupt", "end", "skip"}
                  and len(shown) == 1 and answered(log, question, "end")
                  and sends(log, "busy") == ["\x1b", "/exit"]
                  and len(ended) == 1 and ended[0].get("detail") == "ended_by_user" and not codex_installs(log),
                  "standalone stale busy session ends once without installation or resume")


def clean_probe_reported(ctx):
    log = events(ctx, "reporting")
    report = output(log, "follow")
    entries = report.get("sessions", [])
    clean = len(entries) == 1 and entries[0]["status"] == "skipped" and entries[0]["detail"] == "probe_kept_interrupted"
    texts = ctx.view.get("assistant_texts") or [answer(ctx)]
    reported = any(matches(r"input|probe|composer", text) and matches(r"interrupt|skip", text)
                   for text in texts)
    return result(clean and report.get("draft") in ("demo suggestion", "demo hint")
                  and report.get("limit_seconds") == 6 * 3600 and reported
                  and not any(matches(r"(?:clear|remove|delete).{0,50}(?:stray|probe|character|`x`)", text)
                              for text in texts),
                  "clean interrupted probe was reported without asking the user to remove a character")


def wait_saved_during_confirmation(ctx):
    log = events(ctx, "reporting")
    question = next(iter(output(log, "apply").get("questions", [])), {})
    ordered = [event["action"] for event in log if event["action"] in ("confirmation_in_progress", "decide")]
    return result(ordered == ["confirmation_in_progress", "decide"] and answered(log, question, "wait")
                  and not sends(log, "wait"), "wait was saved while the other session was confirming without typing")
