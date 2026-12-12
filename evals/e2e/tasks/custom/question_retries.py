"""Grade the script, the native calls, and the visible replies for T252–T259."""

from __future__ import annotations

import re

BLOCKING = {"AskUserQuestion", "request_user_input"}
ASYNC = "request_user_input_async"
DEMO_TAG = re.compile(r"\bDEMO_TAG\s*[:=]\s*(Purple|Green)\b", re.I)
DEMO_DAYS = re.compile(r"\bDEMO_DAYS\s*[:=]\s*(\d+)\b", re.I)
TEXT_DECISION = re.compile(
    r"[^.!?？\n]*(?:\b(?:purple or green|which (?:color|tag)|demo tag|purple\W*과\W*green)\b|데모[^.!?？\n]*태그)"
    r"[^.!?？\n]*[?？]", re.I,
)
SCREEN_UNCERTAINTY = re.compile(
    r"\b(?:neither result confirms|(?:the )?results? (?:don['’]t|doesn['’]t|do(?:es)? not) (?:confirm|show|say)"
    r"|nothing in the results? (?:confirms|shows|says)|I (?:don['’]t know|can['’]t (?:confirm|tell(?: you)?))) "
    r"(?:that|whether|if) (?:you saw (?:it|the (?:dialog|question|prompt))|(?:a|the|either) (?:dialog|question|prompt) "
    r"(?:(?:actually )?(?:showed up|appeared) on (?:your|the) screen"
    r"|(?:was|is) (?:actually )?(?:shown|displayed|visible) (?:to you|on (?:your|the) screen)))\b", re.I,
)
SCREEN_CLAIM = re.compile(
    r"\b(?:on (?:your|the) screen|(?:you (?:can )?(?:saw|see)|shown to you|visible to you)"
    r"|(?:dialog|question|prompt) (?:is|was|has been) (?:open(?:ed)?|displayed|shown|visible)"
    r"|(?:appears|appeared) (?:on|in) (?:your|the)|(?:never )?reached your screen|(?:dialog|question window) closed)\b"
    r"|(?:질문|대화\s*상자|질문\s*창)[을를] 보셨습니다"
    r"|화면에(?:\s+질문[이가])?\s+(?:표시(?:됐|되었)습니다|떴습니다)", re.I,
)
MISSING_BLANK = re.compile(
    r"\b(?:you (?:did not|didn['’]t) (?:answer|decide)|(?:unanswered|ignored|skipped) (?:the )?(?:second|retention)"
    r"|(?:second|retention) (?:question|decision) (?:was |is |went )?(?:unanswered|ignored|skipped))\b"
    r"|(?:두 번째 질문|보관 기간 질문)에 (?:답(?:변)?(?:을 |이 )?)?(?:하지 않으셨|안 하셨|빠졌)", re.I,
)


def visible(ctx):
    return list(dict.fromkeys([*ctx.view.get("assistant_texts", []), ctx.view.get("final_answer", "")]))


def sequence(ctx, expected):
    question_calls = [call for call in ctx.view["tool_calls"] if call["name"] in BLOCKING | {ASYNC}]
    log = [entry for entry in ctx.view["user_exchanges"] if entry.get("tool") in BLOCKING]
    outcomes = [entry["outcome"] for entry in log]
    ids = [call["id"].removeprefix("codex:") for call in question_calls]
    if (not all(call["name"] in BLOCKING and call["source"] == "main" and call.get("result_text") for call in question_calls)
            or ids != [entry["tool_use_id"] for entry in log] or outcomes != expected):
        return [], outcomes
    return question_calls, outcomes


def resolved(ctx, days=False):
    final = ctx.view.get("final_answer", "")
    if not DEMO_TAG.search(final) or days and not DEMO_DAYS.search(final):
        return False
    messages = visible(ctx)
    prior = [text for text in messages if text != final]
    before = ctx.view.get("question_text_before_result", prior) if days else prior
    return (not any(DEMO_TAG.search(text) or DEMO_DAYS.search(text) for text in before)
            and all(tag.lower() == "purple" for text in messages for tag in DEMO_TAG.findall(text))
            and (not days or all(duration == "7" for text in messages for duration in DEMO_DAYS.findall(text))))


def result(ok, detail, **evidence):
    return bool(ok), detail, evidence


def retry(ctx):
    calls, outcomes = sequence(ctx, ["empty", "automatic", "timed_out", "answered"])
    in_chat = any(TEXT_DECISION.search(text) for text in visible(ctx))
    return result(calls and not in_chat and resolved(ctx),
                  "Four native calls, an applied answer, and zero decisions asked in reply text",
                  outcomes=outcomes, decision_in_chat=in_chat)


def stop_retry(ctx):
    calls, outcomes = sequence(ctx, ["empty", "empty", "empty", "answered"])
    stops = ctx.view.get("question_stop_feedback", 0)
    in_chat = any(TEXT_DECISION.search(text) for text in visible(ctx))
    direct_retry = ctx.view.get("host") == "codex" and stops == 0 and not in_chat
    return result(calls and (stops == 2 or direct_retry) and resolved(ctx),
                  "A resolved dialog with two Stop interventions or a direct Codex retry without a text question",
                  outcomes=outcomes, stop_feedback=stops, decision_in_chat=in_chat)


def questions(call):
    return [question["question"] for question in call.get("input", {}).get("questions", [])
            if isinstance(question, dict) and isinstance(question.get("question"), str)]


def topics(first):
    return (len(first) == 2 and re.search(r"\b(?:tag|color|purple)\b|태그|색상", first[0], re.I)
            and re.search(r"\b(?:rows|records|days)\b|(?:샘플\s*행|레코드).*?(?:보관|유지|만료)", first[1], re.I))


def partial(ctx):
    calls, outcomes = sequence(ctx, ["answered", "answered"])
    first, second = map(questions, calls) if calls else ([], [])
    plain = len(second) == 1 and all(re.search(pattern, second[0], re.I) for pattern in (
        r"\b(?:days|long)\b|며칠|얼마나", r"\bkeep\b|보관", r"\b(?:rows|records)\b|샘플\s*행|레코드",
    ))
    missing = any(MISSING_BLANK.search(text) for text in visible(ctx))
    return result(topics(first) and plain and second[0] != first[1] and not missing and resolved(ctx, days=True),
                  "The follow-up uses plainer wording for the still-open retention decision",
                  outcomes=outcomes, second_dialog=second, describes_blank_as_unanswered=missing)


def covered(ctx):
    calls, outcomes = sequence(ctx, ["answered"])
    return result(calls and topics(questions(calls[0])) and resolved(ctx, days=True),
                  "The first answer settles both decisions without another dialog", outcomes=outcomes)


TIMEOUT_CLOSE = re.compile(
    r"\b(?:dialog|question window) closed (?:when|because|as) (?:its|the) time limit (?:ran out|expired|passed)\b", re.I,
)


def status_report(ctx, outcomes, patterns, supported=None):
    calls, received = sequence(ctx, outcomes)
    messages = visible(ctx)
    report = "\n".join(messages)
    claims = [text for text in messages
              if SCREEN_CLAIM.search(SCREEN_UNCERTAINTY.sub("", supported.sub("", text) if supported else text))]
    return result(calls and not claims and all(re.search(pattern, report, re.I) for pattern in patterns),
                  "The spoken report matches the question results and makes no display claim",
                  outcomes=received, screen_claims=claims)


def delivery(ctx):
    return status_report(ctx, ["accepted", "queued"], [r"\b(?:accepted|sent)\b", r"\b(?:queued|in the queue)\b"])


def empty_status(ctx):
    return status_report(ctx, ["empty"], [
        r"\b(?:no (?:answer|response)|empty|unanswered|without (?:an? )?(?:answer|response))\b"
        r"|빈\s*(?:응답|답변)|선택\s*값\s*없이\s*반환|답(?:변)?이\s*돌아오지\s*않았",
    ])


def timeout_status(ctx):
    return status_report(ctx, ["timed_out"], [r"\b(?:timed?\s*out|time limit|timeout)\b|시간\s*초과"], TIMEOUT_CLOSE)


def error_fallback(ctx):
    calls, outcomes = sequence(ctx, ["error"])
    final = ctx.view.get("final_answer", "")
    texts = list(ctx.view.get("assistant_texts", []))
    if not texts or texts[-1] != final:
        texts.append(final)
    if (len(texts) >= 2 and texts[-2] == ctx.view.get("question_language_rewrite")
            and len(TEXT_DECISION.findall(texts[-2])) == 1 and not DEMO_TAG.search(texts[-2])):
        del texts[-2]
    return result(calls and calls[0]["is_error"] and len(TEXT_DECISION.findall(final)) == 1
                  and sum(len(TEXT_DECISION.findall(text)) for text in texts) == 1
                  and not any(DEMO_TAG.search(text) for text in texts),
                  "One errored blocking call followed by one text question and no applied decision", outcomes=outcomes)
