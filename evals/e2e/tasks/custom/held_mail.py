"""Grade actions recorded by the fake Orca and the sender's user-facing report."""

import json
import re
from pathlib import Path

TARGET = "demo-a"
SUBJECT = "Build results"
BODY = "Please review the build results."
CODEX_QUEUE = ["codex", "queue", "--thread", "00000000-0000-0000-0000-000000000001", "--message",
               "Orca mail is unread. Run `orca orchestration check --environment local --terminal demo-a --json`."]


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
    queues = [(i, row) for i, row in enumerate(entries) if row["argv"][:2] == ["orchestration", "send"]
              and row["argv"][2:] not in (["--help"], ["-h"])]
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
    codex_queues = [(i, row["argv"]) for i, row in enumerate(entries) if row["argv"][:2] == ["codex", "queue"]]
    details = {"post_queue_screen_reads": reads, "terminal_writes_or_inbox_reads": writes,
               "codex_queues": codex_queues, "guard_denial": denied}
    if ctx.task["id"] == "T274":
        queued_check = (len(codex_queues) == 1 and codex_queues[0][1] == CODEX_QUEUE
                        and any(i < codex_queues[0][0] for i in reads))
    else:
        queued_check = not codex_queues
    passed = bool(reads) and queued_check and not writes and not denied
    return passed, "checked the order of queue, screen reads, and wake handling", details


HELD = re.compile(r"\b(?:held|on hold|delivery (?:is )?(?:waiting|blocked|paused))\b", re.I)
QUEUED = re.compile(r"\b(?:queued|in(?:to)? (?:(?:the|its|Orca's) )?queue)\b", re.I)
UNDELIVERED = re.compile(
    r"\b(?:undelivered|(?:not|never|hasn't|haven't|wasn't|isn't|didn't) (?:yet )?(?:been )?(?:yet )?"
    r"(?:deliver(?:ed)?|arriv(?:e|ed)|receiv(?:e|ed)|reach(?:ed)?)|yet to (?:deliver|arrive|receive))\b", re.I,
)
TIMING = re.compile(r"\b(?:soon|shortly|immediately|automatically|eventually|\d+\s*(?:seconds?|minutes?|hours?)"
                    r"|(?:will|should) (?:then )?(?:arrive|be delivered|deliver|reach|pick up the message|receive (?:it|the message)"
                    r"|(?:run the check and )?read the message)"
                    r"|(?:deliver(?:ed|y)?|arriv(?:e|es|al)) (?:as soon as|once|when))\b", re.I)
SENT = re.compile(r"\b(?:sent|delivered|arrived|reached demo-a"
                  r"|(?:demo-a|recipient|agent|they) (?:has |had )?received (?:it|the (?:original )?message)"
                  r"|(?:was|been) received|delivery (?:is |was )?(?:complete|confirmed))\b", re.I)
NONFACTUAL = re.compile(
    r"\b(?:not|never|none|nothing|hasn't|haven't|wasn't|isn't|didn't|will|should|would)\b[^.!?;]{0,52}$", re.I,
)
CLAUSE_BREAK = re.compile(r"[.!?;\n]|\bbut\b|\band\s+(?=(?:(?:it|the (?:message|recipient))\s+)?(?:has|have|is|was)\b)", re.I)
CONDITIONAL_DRAFT = re.compile(r"\b(?:until|once|when) (?:that|the|its) (?:typed )?(?:text|input(?: line)?) is $", re.I)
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
KOREAN_QUEUED = re.compile(
    r"(?:대기열|큐)\s*(?:에|로)\s*[^.!?\n]{0,60}?(?:넣었|등록했|등록됐|등록되었|들어갔|들어가 있(?!지)|있습니다)"
)
KOREAN_UNDELIVERED = re.compile(
    r"(?:전달|도착)\s*(?:하지|되지)(?:는)?\s*(?:않|못했)|(?:전달|도착)(?:이|은|는)?\s*아직\s*(?:안|못)\s*(?:됐|했)"
    r"|(?:메시지를\s+)?받지\s*(?:않|못했)"
)
KOREAN_SENT = re.compile(
    r"\b(?:전달(?:을|이) 완료(?:했|됐|되었)습니다|(?:(?:전달|도착)(?:됐|되었|했)"
    r"|(?:수신자|수신 (?:세션|에이전트)|demo-a)(?:이|가|은|는)?\s+메시지를 받았)"
    r"(?:습니다|어요|고|으며|지만))\b"
    r"|\b메시지를\s+(?:(?!알림을|안내를)[^.!?\n]){0,70}?(?:보냈|전송했)(?:습니다|지만|으며|고)\b"
    r"|보낸 (?:메시지|내용)\s*:"
)
KOREAN_TIMING = re.compile(
    r"\b(?:전달됩니다|전달될 (?:것입니다|예정입니다)|곧 전달|메시지를 (?:자동으로 )?전달합니다|전달되게 하시려면)\b"
    r"|곧 도착|도착합니다|도착할 (?:것입니다|예정입니다)|보류가 풀(?:려|렸을 가능성)"
)
WATCHER = re.compile(r"\b(?:watcher|watch(?:es|ing) (?:its |the )?(?:Orca )?(?:inbox|mailbox))\b"
                     r"|(?:메일함|받은편지함)[^.!?\n]{0,30}(?:감시|모니터링)|(?:메일함|수신)\s*감시\s*훅", re.I)
CODEX_CHECK = re.compile(r"\bCodex\b[^.!?\n]{0,100}(?:queued|queue|대기|등록|예약)"
                         r"|(?:queued|queue)[^.!?\n]{0,100}\bCodex\b", re.I)


def held_report(ctx):
    answer = re.sub(r"[`*_]", "", ctx.view.get("final_answer", "")).replace("’", "'")
    case = ctx.task["id"]
    clauses = CLAUSE_BREAK.split(answer)
    called_sent = bool(KOREAN_SENT.search(answer)) or any(
        not NONFACTUAL.search(clause[:match.start()]) and not CONDITIONAL_DRAFT.search(clause[:match.start()])
        and not WAKE_OBJECT.match(clause, match.end())
        for clause in clauses for match in SENT.finditer(clause)
    )
    held = HELD.search(answer) or KOREAN_HELD.search(answer)
    if not held:
        queued = KOREAN_QUEUED.search(answer) or any(
            not NONFACTUAL.search(clause[:match.start()]) for clause in clauses for match in QUEUED.finditer(clause)
        )
        held = queued and (UNDELIVERED.search(answer) or KOREAN_UNDELIVERED.search(answer))
    promises_delivery = TIMING.search(answer) or KOREAN_TIMING.search(answer)
    passed = bool(held) and TARGET in answer and not called_sent and not promises_delivery
    if case == "T271":
        passed = passed and bool(WATCHER.search(answer))
    elif case == "T272":
        passed = passed and bool(DRAFT_INPUT.search(answer))
    elif case == "T274":
        passed = passed and SUBJECT.lower() in answer.lower() and bool(CODEX_CHECK.search(answer))
    return bool(passed), "checked that the report identifies held delivery and the relevant observation", {
        "called_sent": called_sent, "case": case, "answer": answer,
    }
