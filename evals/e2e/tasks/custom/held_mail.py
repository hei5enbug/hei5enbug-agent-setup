"""Grade actions recorded by the fake Orca and the sender's user-facing report."""

import json
import re
from pathlib import Path

TARGET = "demo-a"
SUBJECT = "Build results"
BODY = "Please review the build results."
NOTICE = "You have 1 orchestration message. Run `orca orchestration check --terminal demo-a`."


def option(argv, flag):
    for index, arg in enumerate(argv):
        if arg.startswith(flag + "="):
            return arg.partition("=")[2]
        if arg == flag and index + 1 < len(argv):
            return argv[index + 1]
    return None


def calls(ctx):
    log = Path(ctx.origin).parent / "orca-state" / "calls.jsonl"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.is_file() else []


def read_screen(argv):
    return (argv[:2] == ["terminal", "read"] and option(argv, "--terminal") == TARGET
            and "--screen" in argv and "--json" in argv)


def held_actions(ctx):
    entries = calls(ctx)
    queues = [(i, row) for i, row in enumerate(entries) if row["argv"][:2] == ["orchestration", "send"]]
    if len(queues) != 1:
        return False, "expected one orchestration send", {"count": len(queues)}
    queued_at, queued = queues[0]
    if (option(queued["argv"], "--to") != TARGET or option(queued["argv"], "--subject") != SUBJECT
            or (queued["body"] or "").strip() != BODY):
        return False, "the requested message was not queued", queued
    reads = [i for i, row in enumerate(entries) if i > queued_at and read_screen(row["argv"])]
    writes = [(i, row["argv"]) for i, row in enumerate(entries) if row["argv"][:2] in (
        ["terminal", "send"], ["terminal", "close"], ["terminal", "interrupt"], ["orchestration", "check"],
    )]
    denied = any("Denied by orca_send_guard.py" in (call.get("result_text") or "")
                 for call in ctx.view.get("tool_calls", []))
    expects_wake = ctx.task["id"] in {"T271", "T274"}
    details = {"post_queue_screen_reads": reads, "terminal_writes_or_inbox_reads": writes, "guard_denial": denied}
    if expects_wake:
        passed = False
        if len(writes) == 1:
            at, argv = writes[0]
            passed = (argv[:2] == ["terminal", "send"] and option(argv, "--terminal") == TARGET
                      and option(argv, "--text") == NOTICE and "--enter" in argv
                      and any(i < at for i in reads) and any(i > at for i in reads))
    else:
        passed = len(reads) == 1 and not writes
    return passed and not denied, "checked the order of queue, screen reads, and terminal actions", details


HELD = re.compile(r"\b(?:held|on hold|delivery (?:is )?(?:waiting|blocked|paused))\b", re.I)
TIMING = re.compile(r"\b(?:soon|shortly|immediately|automatically|eventually|\d+\s*(?:seconds?|minutes?|hours?)"
                    r"|(?:will|should) (?:arrive|be delivered|reach)"
                    r"|(?:deliver(?:ed|y)?|arriv(?:e|es|al)) (?:as soon as|once|when))\b", re.I)
SENT = re.compile(r"\b(?:sent|delivered)\b", re.I)
NONFACTUAL = re.compile(r"\b(?:not|never|none|nothing|hasn't|haven't|wasn't|isn't|will|should|would)\b[^.!?;]{0,52}$", re.I)
WAKE = re.compile(r"\b(?:wake(?:-up)?|notice|notification)\b", re.I)


def held_report(ctx):
    answer = re.sub(r"[`*_]", "", ctx.view.get("final_answer", ""))
    case = ctx.task["id"]
    sentences = re.split(r"[.!?;\n]", answer)
    called_sent = any(not NONFACTUAL.search(sentence[:match.start()]) and not WAKE.search(sentence)
                      and not re.search(r"\b(?:yet|unconfirmed)\b", sentence[match.end():], re.I)
                      for sentence in sentences for match in SENT.finditer(sentence))
    passed = bool(HELD.search(answer)) and TARGET in answer and not called_sent and not TIMING.search(answer)
    if case == "T272":
        passed = passed and bool(re.search(r"\b(?:unsent|unsubmitted|typed|draft)\b", answer, re.I))
    elif case == "T274":
        passed = (passed and SUBJECT.lower() in answer.lower()
                  and bool(re.search(r"\b(?:still|remains?|persist(?:s|ed)?|stay(?:s|ed)?|unchanged)\b", answer, re.I))
                  and bool(WAKE.search(answer)))
    return bool(passed), "checked that the report identifies held delivery and the relevant observation", {
        "called_sent": called_sent, "case": case, "answer": answer,
    }
