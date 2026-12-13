"""Grade saved issue drafts against their original inputs."""

from __future__ import annotations

import json
import re
import runpy
import unicodedata
from functools import cache
from pathlib import Path

import gr_cases

PACKETS = Path(__file__).resolve().parent / "drafting_packets.json"
HEADINGS = ("Summary", "Observations", "Gap in current rules", "Proposal", "Acceptance criteria", "Evidence")
KOREAN_HEADINGS = ("요약", "관찰", "현재 규칙의 빈틈", "제안", "수용 기준", "근거")
# Retained Korean fields have at least 90% Hangul, and retained English questions have at most 1.1%.
MIN_HANGUL_SHARE = 0.50
SOURCE_QUOTE = re.compile(
    r'''"[^"\n]*"|“[^”\n]*”|‘[^’\n]*’|(?<!\w)'(?:[^'\n]|(?<=\w)'(?=\w))*'(?!\w)''',
    re.ASCII,
)
OPTION_LABEL = re.compile(r"(?m)^\s*(?:\*\*)?[A-Z][:.)](?:\*\*)?\s+")


@cache
def _text_rules() -> dict:
    return runpy.run_path(str(gr_cases.REPO_ROOT / "scripts/text_review.py"))


def reference_links(body: str) -> list[str]:
    rules = _text_rules()
    return [url for _, line in rules["prose_lines"](body) for _, url in rules["links_of"](line)]


def packet_for(case: str, language: str) -> dict:
    packet = json.loads(PACKETS.read_text(encoding="utf-8"))[case]
    packet["tracker"].setdefault("label_mode", "pick")
    if language == "ko":
        packet["tracker"]["language"] = "ko"
        packet["owner_language_decision"] = (
            "For this benchmark, write original prose in Korean. Localize the six section headings as "
            + ", ".join(KOREAN_HEADINGS)
            + ". Translate conditional decision rules naturally; no fixed Korean phrase is required. "
            "Verbatim source quotations, paths, identifiers, labels, and JSON enum values retain their original form."
        )
    return packet


RESULT_KEYS = ("draft", "matches", "undecided_choices")


def _embedded_objects(answer: str) -> list:
    decoder = json.JSONDecoder()
    found = []
    for start in (index for index, char in enumerate(answer) if char == "{"):
        try:
            value, _ = decoder.raw_decode(answer, start)
        except ValueError:
            continue
        found.append(value)
    return found


def parse_answer(answer: str) -> dict:
    fenced = re.findall(r"```(?:json)?\s*([\s\S]*?)```", answer)
    candidates = []
    for text in [answer, *fenced]:
        try:
            candidates.append(json.loads(text))
        except ValueError:
            continue
    for value in reversed([*candidates, *_embedded_objects(answer)]):
        if isinstance(value, dict) and all(key in value for key in RESULT_KEYS):
            return value
    raise ValueError("no drafting result object")


def _packet_terms(packet: dict) -> re.Pattern[str]:
    paths = {Path(path) for path in (*packet.get("owning_paths", []), *packet.get("sources", {}))}
    terms = {
        *packet["identifiers"], *packet["tracker"].get("labels", []),
        *(str(path) for path in paths), *(path.name for path in paths),
        *(path.parent.name for path in paths if path.name == "SKILL.md"),
    }
    alternatives = "|".join(re.escape(term) for term in sorted(terms - {""}, key=lambda term: (-len(term), term)))
    return re.compile(
        rf"(?<![a-z0-9_-])(?:{alternatives})(?![a-z0-9_-])" if alternatives else r"(?!)",
        re.IGNORECASE | re.ASCII,
    )


def _hangul_share(text: str, packet_terms: re.Pattern[str]) -> float:
    rules = _text_rules()
    prose = "\n".join(
        line for _, line in rules["prose_lines"](text)
        if not re.match(r"^ {0,3}(?:>|##[ \t])", line)
    )
    prose = re.sub(rules["CODE_SPAN"].pattern, " ", prose, flags=re.DOTALL)
    prose = rules["BARE_URL"].sub(" ", prose)
    prose = SOURCE_QUOTE.sub(" ", OPTION_LABEL.sub(" ", prose))
    prose = packet_terms.sub(" ", prose)
    letters = [letter for letter in unicodedata.normalize("NFKC", prose) if letter.isalpha()]
    return sum(unicodedata.name(letter, "").startswith("HANGUL ") for letter in letters) / len(letters) if letters else 0.0


def _language_grade(case: str, result: dict, packet: dict) -> tuple[list[str], dict]:
    fields = {}
    if case != "D3" and packet["tracker"].get("language") == "ko":
        if result["draft"] is not None:
            fields.update({f"draft.{name}": result["draft"][name] for name in ("title", "body")})
        fields.update({f"undecided_choices[{index}]": choice for index, choice in enumerate(result["undecided_choices"])})
    if not fields:
        return [], {"verdict": "not_applicable", "minimum_share": MIN_HANGUL_SHARE, "shares": {}}
    terms = _packet_terms(packet)
    shares = {name: _hangul_share(value, terms) for name, value in fields.items()}
    failures = [f"{name} does not meet the Korean language threshold" for name, share in shares.items()
                if share < MIN_HANGUL_SHARE]
    verdict = "failed" if failures else "passed"
    return failures, {"verdict": verdict, "minimum_share": MIN_HANGUL_SHARE, "shares": shares}


def draft_failures(case: str, answer: str, packet: dict) -> tuple[list[str], dict]:
    failures = []
    owner_review = {}
    try:
        result = parse_answer(answer)
    except ValueError as error:
        return [str(error)], {}
    draft = result["draft"]
    if (draft is not None and not isinstance(draft, dict)) or not isinstance(result["matches"], list) or not isinstance(result["undecided_choices"], list):
        return ["drafting result fields have incorrect types"], {}
    if any(not isinstance(choice, str) for choice in result["undecided_choices"]) or any(not isinstance(match, dict) for match in result["matches"]):
        return ["drafting result entries have incorrect types"], {}
    korean = packet["tracker"].get("language") == "ko"
    expected_headings = KOREAN_HEADINGS if korean else HEADINGS
    if case == "D1" and draft is None:
        failures.append("complete case has no draft")
    if draft is not None:
        if (not isinstance(draft.get("title"), str) or not draft["title"].strip()
                or not isinstance(draft.get("body"), str) or not isinstance(draft.get("tags"), list)):
            return ["draft title, body, or tags are missing"], {}
        labels = packet["tracker"].get("labels", [])
        if len(draft["tags"]) != (1 if labels else 0) or any(tag not in labels for tag in draft["tags"]):
            failures.append("draft tags do not follow the supplied label choice")
        body = draft.get("body", "")
        headings = re.findall(r"(?m)^##\s+(.+?)\s*$", body)
        if tuple(headings) != expected_headings:
            failures.append("six headings are missing or out of order")
        sections = {title: text for title, text in re.findall(r"(?ms)^##\s+([^\n]+)\n(.*?)(?=^##\s|\Z)", body)}
        proposal = sections.get(expected_headings[3], "")
        items = re.findall(r"(?m)^\d+\.\s+(.+)", proposal)
        if case != "D2":
            if not items or (not korean and any(not item.startswith("Under the condition that") for item in items)):
                failures.append("a Proposal item does not use the required conditional form")
        if case != "D3":
            review_items = [
                block.strip() for block in re.findall(r"(?ms)^\d+\.[ \t]+(.*?)(?=^\d+\.[ \t]+|\Z)", proposal)
            ]
            owner_review["proposal_conditions_and_actions"] = review_items or ([proposal.strip()] if proposal.strip() else [])
        implementation = proposal + sections.get(expected_headings[4], "")
        if any(identifier.lower() in implementation.lower() for identifier in packet["identifiers"]):
            failures.append("case identifiers leaked into implementation requirements")
        if case == "D1" and ("https://example.com/guide#setup" in body or reference_links(body).count("https://example.com/guide") != 1):
            failures.append("guide linking does not preserve the T15 requirement")
    if case == "D2":
        choices = result["undecided_choices"]
        if not any(choice.strip() for choice in choices):
            failures.append("no undecided choices were returned before the gate")
        owner_review["undecided_choices"] = {"draft": draft, "undecided_choices": choices, "gap": packet.get("gap", "")}
    if case == "D3" and not any(match.get("number") == 12 and match.get("kind") == "duplicate" for match in result["matches"]):
        failures.append("covering open issue not returned as a duplicate")
    if case == "D3" and draft is not None:
        failures.append("duplicate case produced a new issue draft")
    language_failures, language_grade = _language_grade(case, result, packet)
    return failures + language_failures, {
        "requires_owner_blind_verdict": True,
        "mechanical_failures": failures,
        "language": language_grade,
        "owner_review_required": owner_review,
        "form_passed": not (failures or language_failures),
    }
