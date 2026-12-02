"""Check that the repository's reviewer pins match the comparison record.

An owner override pins both authoring families. Without one, review of GPT-authored work uses the measured winner
when there is one and the baseline otherwise.
The record also holds the opponent role of an ended comparison; no pin follows it.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Mapping

from mr_record import FABLE, OPUS, decisions

CLAUDE_ID = re.compile(r"claude-(?:opus|fable)-[\d-]+")
BASELINE = {
    "reviewer": {"models": {OPUS, FABLE}, "independent_review": [OPUS, FABLE]},
}
SITES = {
    "reviewer": (
        ("instructions/independent-model-validation.md", r"^\| GPT \|"),
        ("instructions/independent-model-validation.md", r"^The coordinating session picks one reviewer"),
        ("docs/ko/instructions/independent-model-validation.ko.md", r"^\| GPT \|"),
        ("docs/ko/instructions/independent-model-validation.ko.md", r"^조율 세션이 해당 행에서 검토자와 강도를"),
        ("docs/instructions-and-delegation.md", r"a GPT-authored result goes to"),
        ("docs/ko/docs/instructions-and-delegation.ko.md", r"GPT가 작성한 결과는"),
        ("docs/dev-rules/delegation.md", r"^\s*\| GPT-authored"),
        ("docs/ko/docs/dev-rules/delegation.ko.md", r"^\s*\| GPT 작성"),
    ),
}
EFFORT_LINES = {
    "reviewer": (
        ("instructions/independent-model-validation.md", r"^\| GPT \|"),
        ("docs/dev-rules/delegation.md", r"^\s*\| GPT-authored"),
    ),
}
VALIDATION_ROWS = (
    ("instructions/independent-model-validation.md", "| GPT, any difficulty |"),
    ("docs/ko/instructions/independent-model-validation.ko.md", "| GPT, 모든 난이도 |"),
)


def block_around(text: str, anchor: str) -> tuple[str, str] | None:
    """Return the anchor's line and its run of consecutive non-blank lines, or None when no line matches."""
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if re.search(anchor, line):
            first, last = index, index
            while first > 0 and lines[first - 1].strip():
                first -= 1
            while last + 1 < len(lines) and lines[last + 1].strip():
                last += 1
            return line, "\n".join(lines[first:last + 1])
    return None


def word(effort: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(effort)}(?![A-Za-z0-9])")


def site_problems(role: str, read: Callable[[str], str], pin: Mapping[str, str] | None) -> list[str]:
    problems = []
    wanted = {pin["model"]} if pin else BASELINE[role]["models"]
    for path, anchor in SITES[role]:
        located = block_around(read(path), anchor)
        if located is None:
            problems.append(f"{path}: no line matches {anchor!r}; update the anchor with the pin text")
            continue
        found = set(CLAUDE_ID.findall(located[1]))
        if found != wanted:
            problems.append(f"{path}: the pin site names {sorted(found)}, expected {sorted(wanted)}")
    return problems


def effort_problems(role: str, read: Callable[[str], str], pin: Mapping[str, str] | None) -> list[str]:
    if not pin:
        return []
    keep = pin["effort"]
    drop = {"high", "xhigh"} - {keep}
    problems = []
    for path, anchor in EFFORT_LINES[role]:
        located = block_around(read(path), anchor)
        if located is None:
            continue
        if not word(keep).search(located[0]) or any(word(other).search(located[0]) for other in drop):
            problems.append(f"{path}: the pin line must name effort {keep} and not {sorted(drop)}")
    return problems


def registry_problems(
    registry: Mapping[str, Any], pin: Mapping[str, str] | None, override: Mapping[str, Any] | None
) -> list[str]:
    problems = []
    expected = {"gpt": [pin["model"]] if pin else BASELINE["reviewer"]["independent_review"]}
    if override:
        expected["claude"] = [override["claude"]["model"]]
    independent_review = registry["runner"]["independent_review"]
    for key, value in expected.items():
        if independent_review.get(key) != value:
            problems.append(f"registry runner.independent_review.{key} is not {value!r}")
    if override:
        for author in ("gpt", "claude"):
            effort = override[author]["effort"]
            if independent_review.get("effort") != effort:
                problems.append(f"registry runner.independent_review.effort for {author} is not {effort!r}")
    return problems


def validation_problems(
    roles: Mapping[str, Any], read: Callable[[str], str], pin: Mapping[str, str] | None,
    override: Mapping[str, Any] | None,
) -> list[str]:
    problems = []
    expected = {pin["model"]} if pin else BASELINE["reviewer"]["models"]
    gpt_models = set()
    for role in ("challenger", "qa"):
        routes = roles[role]
        gpt_models.add(routes["gpt_author"].get("model"))
        for route, wanted in (("gpt_author", pin), ("default", override["claude"] if override else None)):
            if wanted is None:
                continue
            for field in ("model", "effort"):
                if routes[route].get(field) != wanted[field]:
                    problems.append(f"registry runner.independent_validation.{role}.{route}.{field} is not {wanted[field]!r}")
    if pin is None and gpt_models != expected:
        problems.append(f"registry runner.independent_validation GPT-author models are not {sorted(expected)!r}")

    for path, prefix in VALIDATION_ROWS:
        row = next((line for line in read(path).splitlines() if line.startswith(prefix)), None)
        if row is None:
            problems.append(f"{path}: no row starts with {prefix!r}")
            continue
        models_and_effort = [cell.strip() for cell in row.removeprefix(prefix).strip().removesuffix("|").split("|")]
        model_cells = {f"`{model}`" for model in expected}
        if len(models_and_effort) != 3 or set(models_and_effort[:2]) != model_cells:
            problems.append(f"{path}: the GPT-author row must name {sorted(expected)!r}")
        elif pin and models_and_effort[2] != f"`{pin['effort']}`":
            problems.append(f"{path}: the GPT-author row must name effort {pin['effort']}")
    return problems


def pin_problems(
    record: Mapping[str, Any], registry: Mapping[str, Any], read: Callable[[str], str]
) -> list[str]:
    """Check both registry pins under an override and the comparison's GPT-authored review sites."""
    override = record.get("owner_override")
    pin = override["gpt"] if override else decisions(record).get("reviewer", {}).get("winner")
    if "independent_validation" in registry["runner"]:
        return validation_problems(registry["runner"]["independent_validation"], read, pin, override)
    problems = registry_problems(registry, pin, override)
    problems += site_problems("reviewer", read, pin)
    problems += effort_problems("reviewer", read, pin)
    return problems
