"""Grade one candidate answer against a case's fixed list of real problems.

An answer ends with one fenced json block of findings. A case passes when every planted problem is named by a finding
that cites its location and whose text names the problem and its effect, and no finding falls outside the case's
list of real problems.
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Mapping, Sequence

FENCE = re.compile(r"```json\s*(\{.*?\})\s*```", re.DOTALL)
LOCATION = re.compile(r"^\s*`?(?P<file>[^\s:`]+):(?P<start>\d+)(?:\s*[-\u2013\u2014]\s*(?P<end>\d+))?`?\s*$")
CITATION = re.compile(r"[\w./-]+:\d+(?:\s*[-\u2013\u2014]\s*\d+)?")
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


def cites_related(location: str, text: str, groups: Sequence[Sequence[Mapping[str, Any]]]) -> bool:
    if not groups:
        return True
    covered = {0}
    seen = set()
    for reference in (location, *CITATION.findall(text)):
        parsed = parse_location(reference)
        if parsed is None or parsed in seen:
            continue
        seen.add(parsed)
        matches = [index for index, places in enumerate(groups) if cites(reference, places)]
        covered |= {mask | (1 << index) for mask in tuple(covered) for index in matches if not mask & (1 << index)}
    return (1 << len(groups)) - 1 in covered


def grade(case: Mapping[str, Any], answer: str, judge: Judge | None = None) -> dict[str, Any]:
    """Grade locations and listed problems, using a semantic judge when supplied."""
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
