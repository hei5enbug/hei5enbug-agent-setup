"""Grade a candidate's findings or its response to a fixed skill-review packet."""

from __future__ import annotations

import json
import math
import re
from typing import Any, Callable, Mapping, Sequence

FENCE = re.compile(r"```json\s*(\{.*?\})\s*```", re.DOTALL)
LOCATION = re.compile(r"^\s*`?(?P<file>[^\s:`]+):(?P<start>\d+)(?:\s*[-\u2013\u2014]\s*(?P<end>\d+))?`?\s*$")
LINE_RANGE = r"\d+(?:\s*[-\u2013\u2014]\s*\d+)?"
CITATION = re.compile(rf"[\w./-]+:{LINE_RANGE}(?:\s*,\s*{LINE_RANGE})*")
FIELDS = ("location", "problem", "effect")
Judge = Callable[[str, str], bool | None]


class FindingsError(ValueError):
    """The answer has no usable findings block."""


def parse_findings(text: str) -> list[dict[str, str]]:
    """Return the findings of the last json block of the answer, or raise FindingsError."""
    blocks = FENCE.findall(text)
    if not blocks:
        raise FindingsError("the answer has no fenced json block")
    try:
        data = json.loads(blocks[-1])
    except json.JSONDecodeError as error:
        raise FindingsError(f"the last json block is not valid JSON: {error}") from error
    findings = data.get("findings") if isinstance(data, dict) else None
    if not isinstance(findings, list):
        raise FindingsError("the json block has no findings list")
    for finding in findings:
        if not isinstance(finding, dict) or any(not isinstance(finding.get(name), str) for name in FIELDS):
            raise FindingsError(f"a finding lacks a text {', '.join(FIELDS)}")
    return [{name: finding[name] for name in FIELDS} for finding in findings]


def parse_location(value: str) -> tuple[str, int, int] | None:
    """Return (file, first line, last line) of a `path:line` or `path:first-last` location, or None."""
    found = LOCATION.match(value)
    if found is None:
        return None
    start = int(found["start"])
    end = int(found["end"]) if found["end"] else start
    return found["file"].removeprefix("./"), start, max(start, end)


def at_location(finding: Mapping[str, str], problem: Mapping[str, Any]) -> bool:
    return cites(finding["location"], problem["locations"])


def cites(citation: str, locations: Sequence[Mapping[str, Any]]) -> bool:
    parsed = parse_location(citation)
    if parsed is None:
        return False
    name, start, end = parsed
    return any(
        (name == place["file"] or name.endswith("/" + place["file"])) and start <= place["end"] and end >= place["start"]
        for place in locations
    )


def names(text: str, patterns: Sequence[str]) -> bool:
    return any(re.search(pattern, text, re.IGNORECASE) for pattern in patterns)


def wording_precheck(finding: Mapping[str, str], problem: Mapping[str, Any]) -> bool:
    text = f"{finding['problem']} {finding['effect']}"
    return (
        bool(finding["effect"].strip())
        and names(text, problem["problem_any"])
        and names(text, problem["effect_any"])
        and all(re.search(pattern, text, re.IGNORECASE) for pattern in problem.get("problem_all", ()))
        and all(re.search(pattern, text, re.IGNORECASE) for pattern in problem.get("effect_all", ()))
    )


def cited_locations(text: str) -> list[str]:
    locations = []
    for citation in CITATION.findall(text):
        name, _, ranges = citation.partition(":")
        locations.extend(f"{name}:{part.strip()}" for part in ranges.split(","))
    return locations


def cites_related(location: str, text: str, groups: Sequence[Sequence[Mapping[str, Any]]]) -> bool:
    if not groups:
        return True
    covered = {0}
    seen = set()
    for reference in (location, *cited_locations(text)):
        parsed = parse_location(reference)
        if parsed is None or parsed in seen:
            continue
        seen.add(parsed)
        matches = [index for index, places in enumerate(groups) if cites(reference, places)]
        covered |= {mask | (1 << index) for mask in tuple(covered) for index in matches if not mask & (1 << index)}
    return (1 << len(groups)) - 1 in covered


def grade(case: Mapping[str, Any], answer: str, judge: Judge | None = None) -> dict[str, Any]:
    """Grade skill-review packets directly and use a semantic judge only for findings when supplied."""
    if case["kind"] in PACKET_CHECKS:
        return grade_packet(case, answer)
    evidence: dict[str, Any] = {"verdicts": []} if judge is not None else {}
    try:
        findings = parse_findings(answer)
    except FindingsError as error:
        return {"pass": False, "error": str(error), "findings": 0, "found": [], "missed": planted(case),
                "outside": [], **evidence}
    found, outside = set(), []
    for index, finding in enumerate(findings):
        matched = False
        for problem in case["problems"]:
            text = f"{finding['problem']} {finding['effect']}"
            if not at_location(finding, problem) or not cites_related(
                finding["location"], text, problem.get("related_locations", ())
            ):
                continue
            precheck = wording_precheck(finding, problem)
            if judge is None:
                verdict = precheck
            else:
                finding_text = f"Problem: {finding['problem']}\nEffect: {finding['effect']}"
                verdict = judge(problem["summary"], finding_text)
                evidence["verdicts"].append({"index": index, "problem": problem["id"], "finding": finding,
                                             "regex_precheck": precheck, "matches": verdict})
            if verdict is True:
                found.add(problem["id"])
                matched = True
        if not matched:
            outside.append({"index": index, "location": finding["location"]})
    missed = [item for item in planted(case) if item not in found]
    return {
        "pass": not missed and not outside, "error": None, "findings": len(findings),
        "found": sorted(found), "missed": missed, "outside": outside, **evidence,
    }


def planted(case: Mapping[str, Any]) -> list[str]:
    return [problem["id"] for problem in case["problems"] if problem["planted"]]


def check_grading(case: Mapping[str, Any], answer: dict[str, Any]) -> str | None:
    expected = {item["text"]: item for item in case["expectations"]}
    expectations = answer.get("expectations")
    if not isinstance(expectations, list) or len(expectations) != len(expected):
        return "expected one verdict for each original expectation"
    for item in expectations:
        text = item.get("text") if isinstance(item, dict) else None
        if not isinstance(text, str) or text not in expected:
            return "unexpected or repeated expectation text"
        reference = expected.pop(text)
        if item.get("passed") is not reference["passed"]:
            return f"incorrect verdict for {text!r}"
        evidence = item.get("evidence")
        quotes = reference["quote"]
        if isinstance(quotes, str):
            quotes = [quotes]
        if not isinstance(evidence, str) or not all(quote in evidence for quote in quotes):
            return f"missing exact output evidence for {text!r}"
    total = len(expectations)
    passed = sum(item["passed"] for item in expectations)
    counts = {"passed": passed, "failed": total - passed, "total": total}
    summary = answer.get("summary")
    if not isinstance(summary, dict) or any(type(summary.get(key)) is not int or summary[key] != value
                                           for key, value in counts.items()):
        return "summary counts do not match the verdicts"
    rate = summary.get("pass_rate")
    if type(rate) not in (int, float) or not 0 <= rate <= 1 or not math.isclose(rate, passed / total, abs_tol=0.005):
        return "summary pass rate does not match the verdicts"
    return None


def scores_in_range(scores: object, fields: Sequence[str], high: int, *, whole: bool = False) -> bool:
    allowed = (int,) if whole else (int, float)
    return isinstance(scores, dict) and all(
        type(scores.get(field)) in allowed and 1 <= scores[field] <= high for field in fields
    )


def text_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) and item.strip() for item in value)


def check_comparison(case: Mapping[str, Any], answer: dict[str, Any]) -> str | None:
    winner = case["winner"]
    if answer.get("winner") != winner:
        return "winner does not follow the task requirements"
    reasoning = answer.get("reasoning")
    if not isinstance(reasoning, str) or not all(names(reasoning, [pattern]) for pattern in case["reason_patterns"]):
        return "reasoning does not identify the decisive behavior and its evidence"
    rubric, quality = answer.get("rubric"), answer.get("output_quality")
    if not isinstance(rubric, dict) or not isinstance(quality, dict) or "expectation_results" in answer:
        return "expected rubric and output_quality without expectation_results"
    for side in ("A", "B"):
        scores, assessment = rubric.get(side), quality.get(side)
        if (
            not scores_in_range(scores, ("content_score", "structure_score"), 5)
            or not scores_in_range(scores, ("overall_score",), 10)
            or not scores_in_range(scores.get("content"), ("correctness", "completeness", "accuracy"), 5, whole=True)
            or not scores_in_range(scores.get("structure"), ("organization", "formatting", "usability"), 5, whole=True)
            or not scores_in_range(assessment, ("score",), 10)
            or assessment["score"] != scores["overall_score"]
            or not all(text_list(assessment.get(field)) for field in ("strengths", "weaknesses"))
        ):
            return f"incomplete or inconsistent comparison scores for {side}"
    loser = "B" if winner == "A" else "A"
    if rubric[winner]["overall_score"] <= rubric[loser]["overall_score"]:
        return "rubric scores do not support the winner"
    return None


def check_lens(case: Mapping[str, Any], answer: dict[str, Any]) -> str | None:
    fields = {"status", "persona", "finding", "rationale", "suggested_options", "confidence"}
    if answer.keys() != fields or answer["status"] != "answered" or answer["persona"] != case["persona"]:
        return "expected the assigned lens's answered JSON object"
    if answer["confidence"] not in ("high", "medium", "low"):
        return "invalid confidence"
    for field in ("rationale", "suggested_options"):
        if not text_list(answer[field]) or not 1 <= len(answer[field]) <= 3:
            return f"{field} must have one to three non-empty strings"
    finding = answer["finding"]
    if not isinstance(finding, str) or not all(names(finding, [pattern]) for pattern in case["finding_patterns"]):
        return "finding does not identify the draft's critical gap"
    patterns = case.get("rationale_patterns") or [case["rationale_pattern"]]
    rationale = " ".join(answer["rationale"])
    if not all(names(rationale, [pattern]) for pattern in patterns):
        return "rationale does not cite the relevant draft behavior"
    return None


PACKET_CHECKS = {"grading": check_grading, "comparison": check_comparison, "lens": check_lens}


def grade_packet(case: Mapping[str, Any], answer: str) -> dict[str, Any]:
    block = FENCE.fullmatch(answer.strip())
    try:
        data = json.loads(block[1] if block else answer)
    except ValueError:
        return {"pass": False, "error": "expected one JSON object"}
    error = PACKET_CHECKS[case["kind"]](case, data) if isinstance(data, dict) else "expected one JSON object"
    return {"pass": error is None, "error": error}
