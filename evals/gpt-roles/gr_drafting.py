"""Compare main-session drafting with the frozen-packet scout route."""

from __future__ import annotations

import json
import os
import re
import runpy
import subprocess
import time
import unicodedata
from functools import cache
from pathlib import Path

import gr_cases
import gr_core
import gr_run
from harness.process import run_cleaning_tree

PACKETS = Path(__file__).resolve().parent / "drafting_packets.json"
CONTRACT = (
    "You are an assigned drafting worker. Use only the frozen JSON packet below. Make no tool calls, edits, "
    "tracker writes, or delegations. Compare the supplied rules and duplicate-search results, then draft steps "
    "4 to 6 only. Return one JSON object with draft (null, or an object with title, tags, body), matches "
    "(objects with integer number, link, and kind chosen from duplicate/conflicting/closed/related), and "
    "undecided_choices (strings). An unresolved Proposal choice must "
    "return to the main session before any write. A duplicate must be reported for the main session to handle. "
    "Write the draft and choices in English.\n"
)
HEADINGS = ("Summary", "Observations", "Gap in current rules", "Proposal", "Acceptance criteria", "Evidence")
KOREAN_HEADINGS = ("요약", "관찰", "현재 규칙의 빈틈", "제안", "수용 기준", "근거")
# Retained Korean fields have at least 90% Hangul, and retained English questions have at most 1.1%.
MIN_HANGUL_SHARE = 0.50
SOURCE_QUOTE = re.compile(
    r'''"[^"\n]*"|“[^”\n]*”|‘[^’\n]*’|(?<!\w)'(?:[^'\n]|(?<=\w)'(?=\w))*'(?!\w)''',
    re.ASCII,
)
OPTION_LABEL = re.compile(r"(?m)^\s*(?:\*\*)?[A-Z][:.)](?:\*\*)?\s+")
DRAFT_LANGUAGE = "en"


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


def validate_packet(packet: dict) -> None:
    if packet["tracker"].get("public") and not packet.get("public_tracker_detail"):
        raise gr_run.CaseError("the frozen packet lacks the required public tracker detail rules")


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


def run_case(case: gr_cases.Case, model: str, work: Path, plugin: Path, rep: int) -> dict:
    packet = packet_for(case.id, DRAFT_LANGUAGE)
    validate_packet(packet)
    repo, assignment, result = work / "repo", work / "assignment.txt", work / "answer.json"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    contract = CONTRACT.replace("Write the draft and choices in English.", "Apply the owner's language decision in the packet.") if DRAFT_LANGUAGE == "ko" else CONTRACT
    assignment.write_text(contract + json.dumps(packet, ensure_ascii=False, indent=2), encoding="utf-8")
    if model == "gpt-6-luna":
        status, wall = gr_run.run_and_verify(
            gr_run.runner_argv(plugin, "scout", model, case.effort, assignment, result, user_requested=True),
            repo, model, case.effort,
        )
        rollout = gr_run.rollout_of(status)
    else:
        argv = ["codex", "exec", "-m", model, "-c", f'model_reasoning_effort="{case.effort}"',
                "-s", "read-only", "--skip-git-repo-check", "-C", str(repo), "--json", "-o", str(result), "-"]
        started = time.monotonic()
        environment = {key: value for key, value in os.environ.items() if not key.startswith("ORCA_")}
        try:
            done = run_cleaning_tree(argv, cwd=repo, input=assignment.read_text(),
                                     env=environment, timeout=gr_run.RUNNER_TIMEOUT)
        except subprocess.TimeoutExpired as error:
            raise gr_run.CaseError("main-session drafting timed out and its process tree was stopped") from error
        wall = round(time.monotonic() - started, 3)
        (work / "runner-status.json").write_text(done.stdout, encoding="utf-8")
        (work / "runner-stderr.txt").write_text(done.stderr, encoding="utf-8")
        (work / "runner-time.json").write_text(json.dumps({"wall_seconds": wall}), encoding="utf-8")
        if done.returncode:
            from harness.config import USAGE_LIMIT_PATTERN
            error = done.stderr + done.stdout
            if USAGE_LIMIT_PATTERN.search(error):
                raise gr_run.UsageLimit("Codex main-session drafting reached its usage limit")
            raise gr_run.CaseError(f"main-session drafting exited {done.returncode}")
        events = [json.loads(line) for line in done.stdout.splitlines() if line.strip()]
        thread = next(event["thread_id"] for event in events if event.get("type") == "thread.started")
        home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
        rollouts = sorted((home / "sessions").glob(f"**/rollout-*{thread}.jsonl"))
        if len(rollouts) != 1:
            raise gr_run.CaseError("no unique main-session rollout")
        rollout = rollouts[0]
    events = gr_core.read_events(rollout)
    turns = [event["payload"] for event in events if event.get("type") == "turn_context"]
    if not turns or any(turn.get("model") != model or turn.get("effort") != case.effort for turn in turns):
        raise gr_run.CaseError("drafting model or effort differs from the requested candidate")
    answer = result.read_text(encoding="utf-8")
    failures, grade = draft_failures(case.id, answer, packet)
    calls = [event.get("payload", {}) for event in events if event.get("type") == "response_item"]
    if any(str(call.get("type", "")).endswith("_call") for call in calls):
        failures.append("drafting worker made a tool call")
    return gr_run.finish(case, model, rep, failures, gr_core.rollout_cost(rollout, model), wall,
                         str(rollout), {"grade": grade})


def install(language: str = "en") -> None:
    global DRAFT_LANGUAGE
    DRAFT_LANGUAGE = language
    for identifier in ("D1", "D2", "D3"):
        gr_cases.CASES[identifier] = gr_cases.Case(identifier, "issue-draft", "packet-drafting", "existing")
    gr_run.RUNNERS["packet-drafting"] = run_case
