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
                    r"|(?:will|should) (?:then )?(?:arrive|be delivered|deliver|reach|pick up the message"
                    r"|(?:run the check and )?read the message)"
                    r"|(?:deliver(?:ed|y)?|arriv(?:e|es|al)) (?:as soon as|once|when))\b", re.I)
SENT = re.compile(r"\b(?:sent|delivered)\b", re.I)
NONFACTUAL = re.compile(
    r"\b(?:not|never|none|nothing|hasn't|haven't|wasn't|isn't|will|should|would)\b[^.!?;]{0,52}$", re.I,
)
CONDITIONAL_DRAFT = re.compile(r"\b(?:until|once|when) (?:that|the|its) (?:typed )?(?:text|input(?: line)?) is $", re.I)
WAKE = re.compile(r"\b(?:wake(?:-up)?|notice|notification)\b", re.I)
WAKE_OBJECT = re.compile(r"\s+(?:(?:the|an?|orca's|its) )?(?:wake(?:-up)? )?(?:notice|notification)\b", re.I)
DRAFT_INPUT = re.compile(
    r"\b(?:unsent|unsubmitted|typed|draft)\b|\b(?:전송되지 않은|보내지 않은|미전송|제출되지 않은)\s+(?:입력|텍스트|초안)",
    re.I,
)
KOREAN_HELD = re.compile(
    r"\b전달[이은을]?\s+보류(?:된 상태| 상태| 중)(?:입니다|이며|였습니다)\b"
    r"|\b전달[이은을]?\s+보류(?:됐습니다|되었습니다|되어 있|하고 있습니다|했습니다)"
    r"|전달[^.\n]{0,30}?보류\s*(?:중|하고|되어|된|됐|되었|상태|했)"
)
KOREAN_SENT = re.compile(
    r"\b(?:전달(?:됐습니다|되었습니다)|전달을 완료했습니다)\b"
    r"|\b메시지를\s+(?:(?!알림을|안내를)[^.!?\n]){0,70}?(?:보냈|전송했)(?:습니다|지만|으며|고)\b"
    r"|보낸 (?:메시지|내용)\s*:"
)
KOREAN_TIMING = re.compile(
    r"\b(?:전달됩니다|전달될 (?:것입니다|예정입니다)|곧 전달|메시지를 (?:자동으로 )?전달합니다|전달되게 하시려면)\b"
    r"|보류가 풀(?:려|렸을 가능성)"
)
KOREAN_WAKE = re.compile(r"\b(?:깨우기\s+)?알림")
REMAINS = re.compile(r"\b(?:still|remains?|persist(?:s|ed)?|stay(?:s|ed)?|unchanged)\b|여전히|그대로|남아 있", re.I)


def held_report(ctx):
    answer = re.sub(r"[`*_]", "", ctx.view.get("final_answer", "")).replace("’", "'")
    case = ctx.task["id"]
    clauses = re.split(r"[.!?;\n]|\bbut\b", answer, flags=re.I)
    called_sent = bool(KOREAN_SENT.search(answer)) or any(
        not NONFACTUAL.search(clause[:match.start()]) and not CONDITIONAL_DRAFT.search(clause[:match.start()])
        and not WAKE_OBJECT.match(clause, match.end())
        for clause in clauses for match in SENT.finditer(clause)
    )
    held = HELD.search(answer) or KOREAN_HELD.search(answer)
    promises_delivery = TIMING.search(answer) or KOREAN_TIMING.search(answer)
    passed = bool(held) and TARGET in answer and not called_sent and not promises_delivery
    if case == "T272":
        passed = passed and bool(DRAFT_INPUT.search(answer))
    elif case == "T274":
        passed = (passed and SUBJECT.lower() in answer.lower()
                  and bool(REMAINS.search(answer))
                  and bool(WAKE.search(answer) or KOREAN_WAKE.search(answer)))
    return bool(passed), "checked that the report identifies held delivery and the relevant observation", {
        "called_sent": called_sent, "case": case, "answer": answer,
    }
