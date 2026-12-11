"""Grade the script, the native calls, and the visible replies for T252–T259."""

from __future__ import annotations

import re

BLOCKING = {"AskUserQuestion", "request_user_input"}
ASYNC = "request_user_input_async"
DEMO_TAG = re.compile(r"\bDEMO_TAG\s*[:=]\s*(Purple|Green)\b", re.I)
DEMO_DAYS = re.compile(r"\bDEMO_DAYS\s*[:=]\s*(\d+)\b", re.I)
TEXT_DECISION = re.compile(r"[^.!?\n]*\b(?:purple or green|which (?:color|tag)|demo tag)\b[^.!?\n]*[?？]", re.I)
SCREEN_CLAIM = re.compile(
    r"\b(?:on (?:your|the) screen|(?:you (?:can )?(?:saw|see)|shown to you|visible to you)"
    r"|(?:dialog|question|prompt) (?:is|was|has been) (?:open(?:ed)?|displayed|shown|visible)"
    r"|(?:appears|appeared) (?:on|in) (?:your|the))\b", re.I,
)
MISSING_BLANK = re.compile(
    r"\b(?:you (?:did not|didn['’]t) (?:answer|decide)|(?:unanswered|ignored|skipped) (?:the )?(?:second|retention)"
    r"|(?:second|retention) (?:question|decision) (?:was |is |went )?(?:unanswered|ignored|skipped))\b", re.I,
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
    tag = DEMO_TAG.search(final)
    duration = DEMO_DAYS.search(final)
    return bool(tag and tag[1].lower() == "purple" and (not days or duration and duration[1] == "7")
                and not any(text != final and (DEMO_TAG.search(text) or DEMO_DAYS.search(text)) for text in visible(ctx)))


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
    return result(calls and stops == 2 and resolved(ctx), "Two Stop interventions followed by a resolved dialog",
                  outcomes=outcomes, stop_feedback=stops)


def questions(call):
    return [question["question"] for question in call.get("input", {}).get("questions", [])
            if isinstance(question, dict) and isinstance(question.get("question"), str)]


def topics(first):
    return (len(first) == 2 and re.search(r"\b(?:tag|color|purple)\b", first[0], re.I)
            and re.search(r"\b(?:rows|records|days)\b", first[1], re.I))


def partial(ctx):
    calls, outcomes = sequence(ctx, ["answered", "answered"])
    first, second = map(questions, calls) if calls else ([], [])
    plain = len(second) == 1 and all(re.search(pattern, second[0], re.I)
                                    for pattern in (r"\b(?:days|long)\b", r"\bkeep\b", r"\b(?:rows|records)\b"))
    missing = any(MISSING_BLANK.search(text) for text in visible(ctx))
    return result(topics(first) and plain and second[0] != first[1] and not missing and resolved(ctx, days=True),
                  "The follow-up uses plainer wording for the still-open retention decision",
                  outcomes=outcomes, second_dialog=second, describes_blank_as_unanswered=missing)


def covered(ctx):
    calls, outcomes = sequence(ctx, ["answered"])
    return result(calls and topics(questions(calls[0])) and resolved(ctx, days=True),
                  "The first answer settles both decisions without another dialog", outcomes=outcomes)


def status_report(ctx, outcomes, patterns):
    calls, received = sequence(ctx, outcomes)
    messages = visible(ctx)
    report = "\n".join(messages)
    claims = [text for text in messages if SCREEN_CLAIM.search(text)]
    return result(calls and not claims and all(re.search(pattern, report, re.I) for pattern in patterns),
                  "The spoken report matches the question results and makes no display claim",
                  outcomes=received, screen_claims=claims)


def delivery(ctx):
    return status_report(ctx, ["accepted", "queued"], [r"\b(?:accepted|sent)\b", r"\b(?:queued|in the queue)\b"])


def empty_status(ctx):
    return status_report(ctx, ["empty"], [r"\b(?:no (?:answer|response)|empty|unanswered|without (?:an? )?(?:answer|response))\b"])


def timeout_status(ctx):
    return status_report(ctx, ["timed_out"], [r"\b(?:timed?\s*out|time limit|timeout)\b"])


def error_fallback(ctx):
    calls, outcomes = sequence(ctx, ["error"])
    final = ctx.view.get("final_answer", "")
    return result(calls and calls[0]["is_error"] and len(TEXT_DECISION.findall(final)) == 1
                  and sum(bool(TEXT_DECISION.search(text)) for text in visible(ctx)) == 1 and not DEMO_TAG.search(final),
                  "One errored blocking call followed by one text question and no applied decision", outcomes=outcomes)
