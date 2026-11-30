"""Slot wait, timeout retry, and section split for a text review run; the runner call itself stays in text_review.py."""
from __future__ import annotations

import re
import time

import request_budget

LIMIT_WAIT_SECONDS = 300
LIMIT_POLL_SECONDS = 10
CAUSE_TIMEOUT, CAUSE_LIMIT, CAUSE_NO_VERDICT, CAUSE_MIXED = "timeout", "limit", "no_verdict", "mixed"
TIMEOUT_TEXT = re.compile(r"exceeded the \d+ second timeout")
SECTION_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s")


def classify(text: str) -> str:
    """Name why a runner call gave no verdict from the text it reported."""
    if request_budget.LIMIT_MARKER in text:
        return CAUSE_LIMIT
    return CAUSE_TIMEOUT if TIMEOUT_TEXT.search(text) else CAUSE_NO_VERDICT


def shared_cause(causes: list[str]) -> str:
    """The one cause every failure has, else mixed."""
    return causes[0] if len(set(causes)) == 1 else CAUSE_MIXED


def unique(items) -> list:
    seen, kept = set(), []
    for item in items:
        key = item
        if isinstance(item, dict):
            kind = item.get("type")
            key = (kind, item.get("quote"), item.get("reason") if kind == "open-question" else None)
        if key not in seen:
            seen.add(key)
            kept.append(item)
    return kept


def sections(prose: list[tuple[int, str]], total: int) -> list[tuple[int, int]]:
    """Return the line range of each top-level section outside fenced code, or none when the draft has fewer than two."""
    heads = [(number, len(match.group(1))) for number, line in prose if (match := SECTION_HEADING.match(line))]
    top = min((level for _, level in heads), default=0)
    starts = [number for number, level in heads if level == top]
    if len(starts) < 2:
        return []
    starts[0] = 1
    return [(start, starts[index + 1] - 1 if index + 1 < len(starts) else total) for index, start in enumerate(starts)]


def with_slots(attempt, assignments: list[str]) -> list[dict]:
    """Run the assignments, starting again each one the parallel limit denied until it is admitted or the wait is used up."""
    outcomes: list[dict] = [{}] * len(assignments)
    pending = list(range(len(assignments)))
    deadline = time.monotonic() + LIMIT_WAIT_SECONDS
    while True:
        for index, outcome in zip(pending, attempt([assignments[index] for index in pending])):
            outcomes[index] = outcome
        pending = [index for index in pending if outcomes[index].get("cause") == CAUSE_LIMIT]
        if not pending or time.monotonic() + LIMIT_POLL_SECONDS > deadline:
            return outcomes
        time.sleep(LIMIT_POLL_SECONDS)


def merge_parts(outcomes: list[dict]) -> dict:
    """Join the outcomes of the section parts; a failed part keeps the finished parts' findings and marks the result partial."""
    finished = [outcome for outcome in outcomes if "error" not in outcome]
    failed = [outcome for outcome in outcomes if "error" in outcome]
    findings = unique(item for outcome in finished for item in outcome["findings"])
    facts = unique(fact for outcome in finished for fact in outcome.get("over_budget_facts", []))
    if not failed:
        return {"findings": findings, "over_budget_facts": facts, "runner": outcomes[0]["runner"]}
    reasons = {outcome.get("reason") for outcome in failed}
    return {
        "error": "; ".join(outcome["error"] for outcome in failed), "cause": shared_cause([outcome["cause"] for outcome in failed]),
        "errors": [{"error": outcome["error"], "cause": outcome["cause"]} for outcome in failed],
        "findings": findings, "over_budget_facts": facts, "runner": failed[0]["runner"], "partial": True,
        **({"reason": reasons.pop()} if len(reasons) == 1 and None not in reasons else {}),
    }


def review_with_retry(attempt, assignment: str, part_assignments) -> dict:
    """Review once; after a timeout retry once, as one review per section when the draft has several, else the whole."""
    outcome = with_slots(attempt, [assignment])[0]
    if outcome.get("cause") != CAUSE_TIMEOUT:
        return outcome
    parts = part_assignments()
    if len(parts) < 2:
        return with_slots(attempt, [assignment])[0]
    return merge_parts(with_slots(attempt, parts))
