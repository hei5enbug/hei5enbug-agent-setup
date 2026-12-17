#!/usr/bin/env python3
"""Check a draft text for patterns the text alone decides, then, for the long kinds, have a context-free reviewer read it."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from text_review_retry import (  # noqa: E402
    CAUSE_TIMEOUT, classify, review_with_retry, sections, shared_cause, unique,
)
import text_review_values as values  # noqa: E402
from text_review_figures import split_figures  # noqa: E402

KINDS = (
    "pr-description", "review-reply", "issue-body", "ticket-comment", "commit-message",
    "chat-message", "shared-document", "final-report", "other",
)
REVIEWED_KINDS = frozenset({"pr-description", "issue-body", "shared-document"})
REVIEW_MODELS = {kind: "gpt-6.1-sol" for kind in REVIEWED_KINDS}
DEFAULT_TIMEOUT = 600
DEFAULT_REVIEWS = 1
SERVICE_TIERS = ("fast",)
RUNNER_GRACE_SECONDS = 60
RUNNER_TIMEOUT_STAGES = 4
FINAL_REPORT_KIND = "final-report"
EXIT_OK, EXIT_FINDINGS, EXIT_USAGE, EXIT_REVIEW_FAILED, EXIT_USAGE_LIMIT = 0, 1, 2, 3, 4
USAGE_LIMIT_REASON = "usage_limit"
FAILURE_TAIL_LIMIT = 500
FINDING_TYPES = ("removable", "missing", "ambiguous", "wording", "open-question")
LINE_TEXT_LIMIT = 160
IDENTIFIER_MAX_LENGTH = 80
IDENTIFIER_LIST_MINIMUM = 3
LABEL_MAX_LENGTH = 40
AGENT_FACING_KINDS = ("issue-body",)
REVIEWER_NOT_USED = "not_used_for_kind"

UNCHANGED_PATTERNS = (
    r"\b(?:is|are|was|were|stays?|remains?)\s+(?:still\s+)?unchanged\b",
    r"\b(?:does|did)(?:\s+not|n't)\s+change\b",
    r"\bno\s+changes?\s+(?:to|in)\b",
    r"\bnothing\s+changes\b",
    r"변경(?:이|은)?\s*없",
    r"바뀌지\s*않",
    r"그대로(?:이다|다|입니다|예요|이에요|임)",
)

REVIEWER_INSTRUCTIONS = """\
You have no conversation context. Review the draft below, which is addressed to a reader who will decide or act on \
it. Run two passes over the whole draft, not only a changed part. When the sources include a diff of the draft \
itself, report text outside that diff only where the change made it wrong or redundant.

Cut pass: report each sentence or link that can be deleted without the reader losing a fact needed to decide or act. \
This includes a sentence or link that restates a linked source, an adjacent table or figure, another section, a \
diff the reader sees with the text, or what the body and history of the ticket, pull request, or thread the text goes \
into, when a source gives them, already told the people the text addresses, unless the sentence corrects an earlier \
statement there or gives an addressed person who took no part in that history the background they need to act; a \
list of names such a diff shows; the rule that requires a listed check, though never why a required check was not \
done; a statement that something does not change, unless a reader would otherwise act wrongly; a link whose target \
another listed link already covers; an offer to do more if the reader wants, or an invitation to object to a choice \
the author made; and items of one kind that should be one line.

Completeness pass: enumerate every requirement in User messages, including answers and corrections, and check each \
against the full draft. Report each requirement the draft omits or changes as missing, quoting the user's exact \
words for that requirement. Sources supply evidence for checking claims. Only User messages supply requirements \
for this pass. Leave out requirements introduced only by an agent, a skill, or another source. Also report each \
stage, phase, or division of a procedure or plan that the draft refers to by its number alone, such as "step 0", \
without its title beside the number, and each number that names two things. A number that states a quantity or a \
value, such as a depth limit, a count, or a version, is not one.

Report each unclear point in a user message, source, or draft, each likely misreading in the draft, and each point \
you disagree with on evidence as an open-question. Quote the point and explain why the author needs to ask the user, \
naming the plausible readings when there is more than one and citing evidence for a disagreement. If a requirement \
is unclear, raise the question before treating it as missing or changed.

When a length budget is given and the draft exceeds it, also list each fact that cutting to the budget would lose. An \
author's note gives the author's reason for keeping a sentence that an earlier run flagged; accept or reject each \
note on its merits.

Before you answer, go through every sentence and link of the draft in order and decide for each one whether the cut \
pass removes it. A title, a heading, a commit subject, and the opening sentence that states the text's main point \
are never removable. Report nothing else, and report no finding you cannot quote or point to. The destination's writing \
rules take precedence: never report as removable what they require. Judge each finding for the reader named below; \
a fact that reader has not seen, such as a change made beyond the request, is not a restatement. Report only a \
finding a careful editor would make on any reading, not a matter of taste; a careful draft should get an empty list.

Answer with one JSON object in a ```json fence and nothing after it:
{"findings": [{"type": "removable" | "missing" | "ambiguous" | "wording" | "open-question", "quote": "...", "reason": "..."}], \
"over_budget_facts": ["..."]}
For a wording finding, add a nonempty "rewrite" string. An empty findings list means the draft passes.
"""

KOREAN_WORDING_REFERENCE = Path(__file__).resolve().parents[1] / "instructions/korean-translationese.md"
KOREAN_WORDING = """\
For Korean prose, read {reference} and use its signals to look for awkward, translated, or machine-written wording. \
Report each phrase that reads awkwardly in context as wording, with a natural rewrite that preserves its meaning, \
facts, numbers, identifiers, and code spans. Leave natural phrases alone even if they match a signal. Skip this check \
for English prose.
"""

PART_HEADING = "## Part of the draft to review\n"
PART_TEXT = """\
You review lines {start} to {end}, counting the first draft line as line 1. Report draft findings and facts that \
cutting to the budget would lose only for these lines. Content elsewhere in the \
draft counts as present. Never report it as missing, and never report a sentence in these lines as a restatement of \
it. The reviewer of the part starting at line 1 checks requirements against the whole draft and reports findings \
anchored to user messages or sources. Use the whole draft, destination writing rules, user messages, and sources \
as reference.
"""

TOOL_MARK_HEADING = "## Cut item: tool marks\n"
TOOL_MARK_ITEM = """\
Also report as removable each tool mark that says which tool did or checked the work. The text states only the kind \
of check and its result. A tool mark is a model name, version, or reasoning effort; an agent host; a plugin, script, \
runner, session, or worker name; or wording that says an AI or an agent did it. Report it also inside a title, a \
heading, a commit subject, or an opening sentence, which the cut pass above otherwise never removes, and quote only \
the phrase there. These are not tool marks: a tool that is the subject of the work, such as a model setting that the \
diff changes or the tool a ticket is about, and a last-line agent signature such as `by <agent host>` that the \
destination's rules require on a review comment or reply. The destination's rules keep only the signature line: \
report any other signature, credit, or provenance line even when they ask for it. When the user's request \
asks the text to name a tool, a tool mark that the request names is not removable.
"""

STAGE_REFERENCES = (
    re.compile(r"\b(?i:steps?|stages?|phases?)\s+\d+(?![\dA-Za-z_])(?!\s*[:：(–—-])(?!\s+[A-Z\"“`*])"),
    re.compile(r"(?<![\w.])\d+\s*단계(?!\s*[:：(–—-])"),
    re.compile(r"단계\s*\d+(?!\d)"),
)
STAGE_QUANTITY_BEFORE = re.compile(r"(?:최대|최소|깊이|수준)\s*$")
STAGE_QUANTITY_AFTER = re.compile(r"\s*(?:이내|이하|이상|미만|초과)")

FLAGGED_HEADING = "## Lines the text check flagged\n"
FLAGGED_EXPLANATIONS = {
    "unchanged-only": (
        "Each line below may say only that something is unchanged. Report it as removable unless a reader would act "
        "wrongly without it.\n"
    ),
    "identifier-list": (
        "Each line below is a list item that names three or more identifiers. Report it as removable when its names "
        "only repeat what a diff or source the reader sees already lists. Never report it when the destination's "
        "writing rules require those names, such as the commands run or the tests added.\n"
    ),
    values.RULE: values.CHECK_EXPLANATION,
    "stage-number-alone": (
        "Each line below may refer to a stage, phase, or division of a procedure or plan by its number alone. Report "
        "it as ambiguous unless its title stands beside the number or the number states a quantity or a value.\n"
    ),
}

READERS = {
    "pr-description": "a reviewer who sees the diff next to this text.",
    "issue-body": "someone who reads only this issue and its links, not the conversation or a diff.",
    "shared-document": "a colleague who reads only this document and its links.",
}

LIST_ITEM = re.compile(r"^(\s*)(?:[-*+]|\d+[.)])\s+(.*)$")
FENCE_OPEN = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
HEADING = re.compile(r"^\s{0,3}#{1,6}\s")
LINK_TARGET = re.compile(r"\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
LINK_LABEL = re.compile(
    r"(?<![!\\])\[(?P<markdown>(?:\\.|[^\]\\])+)\]"
    r"""\(\s*(?:<[^<>]*>|[^\s)<>]+)(?:\s+(?:"[^"]*"|'[^']*'|\([^)]*\)))?\s*\)"""
    r"|(?<!\\)<[A-Za-z][A-Za-z0-9+.-]*:[^\s<>|]+\|(?P<chat>[^<>|]+)>"
)
LABEL_FORMAT = re.compile(r"(\*{1,3}|_{1,3}|~{1,2}|`+)(.+)\1")
ITEM_NUMBER = re.compile(r"(?:(?:PR|pull request|issue|ticket|page|message)\s+)?(?:\\?#)?[0-9]+", re.IGNORECASE)
BARE_URL = re.compile(r"https?://[^\s<>)\]]+")
URL_TRAILING = ".,;:!?"
TICKET_KEY = re.compile(r"(?<![A-Za-z0-9_-])([A-Z][A-Z0-9]{1,9})-[0-9]+(?![A-Za-z0-9_-])")
STANDARD_PREFIXES = frozenset({"UTF", "SHA", "ISO", "RFC", "IEEE", "HTTP", "TLS", "MD", "AES", "RSA", "CVE", "GPT"})
LABEL = re.compile(r"^([^:：]{1,%d}?)\s*[:：](?!//)" % LABEL_MAX_LENGTH)
BACKTICK_RUN = re.compile(r"`+")
NO_RUNNER = {"exit": None, "verified": None}
JSON_FENCE = re.compile(r"(`{3,})json[ \t]*\n(.*?)\n\1", re.DOTALL)
USAGE_LIMIT_OUTPUT = re.compile(r"usage[\s_-]?limit", re.IGNORECASE)


class TextReviewError(Exception):
    def __init__(self, message: str, code: int = EXIT_USAGE) -> None:
        super().__init__(message)
        self.code = code


class ReviewFailure(TextReviewError):
    def __init__(self, message: str, runner: dict, reason: str | None = None) -> None:
        super().__init__(message, EXIT_REVIEW_FAILED)
        self.runner = runner
        self.reason = reason


def read_input(path: str) -> str:
    try:
        if path == "-":
            return sys.stdin.read()
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise TextReviewError(f"cannot read {path}: {error}") from error


def prose_lines(text: str) -> list[tuple[int, str]]:
    """Return the numbered lines outside fenced code blocks."""
    kept: list[tuple[int, str]] = []
    fence: str | None = None
    for number, line in enumerate(text.splitlines(), start=1):
        opening = FENCE_OPEN.match(line)
        if fence is None:
            if opening:
                fence = opening.group(1)
            else:
                kept.append((number, line))
        elif opening and opening.group(1)[0] == fence[0] and len(opening.group(1)) >= len(fence) and not line.strip().strip(fence[0]):
            fence = None
    return kept


def code_spans(line: str) -> list[str]:
    return [match.group(2) for match in CODE_SPAN.finditer(line)]


def without_code(line: str) -> str:
    return CODE_SPAN.sub(" ", line)


def collect_items(lines: list[tuple[int, str]]) -> list[dict]:
    """Group list items with their indented continuation lines, resetting at headings and prose."""
    items: list[dict] = []
    stack: list[dict] = []
    group = 0
    current: dict | None = None
    for number, line in lines:
        match = LIST_ITEM.match(line)
        if match:
            indent = len(match.group(1).expandtabs(4))
            while stack and stack[-1]["indent"] >= indent:
                stack.pop()
            current = {"line": number, "indent": indent, "text": match.group(2), "group": group,
                       "parent": stack[-1]["line"] if stack else 0, "raw": line}
            items.append(current)
            stack.append(current)
        elif not line.strip():
            continue
        elif HEADING.match(line) or not line[0].isspace():
            group += 1
            stack.clear()
            current = None
        elif current is not None:
            current["text"] += " " + line.strip()
    return items


def finding(rule: str, number: int, line: str) -> dict:
    return {"rule": rule, "line": number, "text": line.rstrip()[:LINE_TEXT_LIMIT]}


def identifier_list(items: list[dict], lines: dict[int, str]) -> list[dict]:
    found = []
    for item in items:
        identifiers = [span for span in code_spans(item["text"]) if not any(c.isspace() for c in span) and len(span) <= IDENTIFIER_MAX_LENGTH]
        if len(identifiers) >= IDENTIFIER_LIST_MINIMUM:
            found.append(finding("identifier-list", item["line"], lines[item["line"]]))
    return found


def repeated_check(items: list[dict], lines: dict[int, str]) -> list[dict]:
    found = []
    seen_spans: set[tuple] = set()
    seen_labels: set[tuple] = set()
    for item in items:
        scope = (item["group"], item["parent"])
        spans = code_spans(item["text"])
        span_key = (scope, " ".join(spans[0].split())) if spans else None
        label = LABEL.match(without_code(item["text"]).strip())
        label_key = (scope, label.group(1).strip().lower()) if label and label.group(1).strip() else None
        if (span_key and span_key in seen_spans) or (label_key and label_key in seen_labels):
            found.append(finding("repeated-check", item["line"], lines[item["line"]]))
        if span_key:
            seen_spans.add(span_key)
        if label_key:
            seen_labels.add(label_key)
    return found


def ticket_key(lines: list[tuple[int, str]]) -> list[dict]:
    found = []
    for number, line in lines:
        bare = BARE_URL.sub(" ", LINK_TARGET.sub("] ", without_code(line)))
        if any(match.group(1) not in STANDARD_PREFIXES for match in TICKET_KEY.finditer(bare)):
            found.append(finding("ticket-key", number, line))
    return found


def identifier_only_links(lines: list[tuple[int, str]]) -> list[dict]:
    found = []
    for number, line in lines:
        code = list(CODE_SPAN.finditer(line))
        for match in LINK_LABEL.finditer(line):
            if any(span.start() <= match.start() < span.end() for span in code):
                continue
            label = (match.group("markdown") or match.group("chat")).strip()
            while wrapper := LABEL_FORMAT.fullmatch(label):
                label = wrapper.group(2).strip()
            key = TICKET_KEY.fullmatch(label)
            if ITEM_NUMBER.fullmatch(label) or (key and key.group(1) not in STANDARD_PREFIXES):
                found.append(finding("identifier-only-link", number, line))
                break
    return found


def unchanged_only(lines: list[tuple[int, str]]) -> list[dict]:
    patterns = [re.compile(pattern, re.IGNORECASE) for pattern in UNCHANGED_PATTERNS]
    return [finding("unchanged-only", number, line) for number, line in lines
            if any(pattern.search(without_code(line)) for pattern in patterns)]


def stage_number_alone(lines: list[tuple[int, str]]) -> list[dict]:
    found = []
    for number, line in lines:
        plain = without_code(line)
        if any(not (STAGE_QUANTITY_BEFORE.search(plain[:match.start()]) or STAGE_QUANTITY_AFTER.match(plain, match.end()))
               for pattern in STAGE_REFERENCES for match in pattern.finditer(plain)):
            found.append(finding("stage-number-alone", number, line))
    return found


def links_of(line: str) -> list[tuple[int, str]]:
    plain = without_code(line)
    found = [(match.start(1), match.group(1)) for match in LINK_TARGET.finditer(plain)]
    blanked = LINK_TARGET.sub(lambda match: " " * len(match.group(0)), plain)
    found += [(match.start(), match.group(0).rstrip(URL_TRAILING)) for match in BARE_URL.finditer(blanked)]
    return sorted(found)


def same_page_links(lines: list[tuple[int, str]]) -> list[dict]:
    found = []
    earlier: dict[str, list[bool]] = {}
    for number, line in lines:
        flagged = False
        for _, url in links_of(line):
            base, _, fragment = url.partition("#")
            if not base:
                continue
            seen = earlier.setdefault(base, [])
            if seen and (fragment or any(seen)):
                flagged = True
            seen.append(bool(fragment))
        if flagged:
            found.append(finding("same-page-links", number, line))
    return found


def check_text(text: str, kind: str | None, no_ticket_keys: bool, detail_reasons: dict[str, str] | None = None) -> tuple[list[dict], list[dict]]:
    """Return the findings and, separately, the advisories that only a reader of the whole text can judge."""
    lines = prose_lines(text)
    numbered = dict(lines)
    items = collect_items(lines)
    found = repeated_check(items, numbered) + same_page_links(lines) + identifier_only_links(lines)
    advisories = unchanged_only(lines) + stage_number_alone(lines)
    if kind not in AGENT_FACING_KINDS:
        advisories += identifier_list(items, numbered)
    if no_ticket_keys:
        found += ticket_key(lines)
    if kind in values.DETAIL_KINDS:
        detail_found, detail_advisories, _ = values.detail_values(lines, detail_reasons or {})
        found += detail_found
        advisories += detail_advisories
    return sort_items(found), sort_items(advisories)


def detail_reasons_of(args: argparse.Namespace, text: str) -> dict[str, str]:
    """The author's reasons for sentences that hold detail values, from `--detail-reason` arguments."""
    try:
        return values.parse_reasons(args.detail_reason, prose_lines(text))
    except ValueError as error:
        raise TextReviewError(str(error)) from error


def kept_detail_notes(text: str, kind: str, reasons: dict[str, str]) -> list[str]:
    """The reviewer notes for each sentence the author kept with a reason."""
    if kind not in values.DETAIL_KINDS:
        return []
    return values.reason_notes(values.detail_values(prose_lines(text), reasons)[2])


def sort_items(items: list[dict]) -> list[dict]:
    return sorted(items, key=lambda item: (item["line"], item["rule"]))


def missing_reuse_reasons(text: str, candidates) -> list[str]:
    missing = []
    lines = [line for _, line in prose_lines(text)]
    for candidate in sorted(set(candidates)):
        name = re.escape(candidate)
        pattern = rf"^[ \t>]*[-*] +`{name}` +— +\S.*"
        if not any(re.match(pattern, line) for line in lines):
            missing.append(candidate)
    return missing


def fenced(content: str) -> str:
    longest = max((len(run) for run in BACKTICK_RUN.findall(content)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}\n{content.rstrip(chr(10))}\n{fence}"


def named_files(heading: str, files: list[tuple[str, str]]) -> list[str]:
    if not files:
        return []
    return [f"## {heading}\n", *[f"### {name}\n\n{fenced(content)}\n" for name, content in files]]


def flagged_section(advisories: list[dict]) -> list[str]:
    if not advisories:
        return []
    parts = [FLAGGED_HEADING]
    for rule, explanation in FLAGGED_EXPLANATIONS.items():
        lines = "\n".join(item["text"] for item in advisories if item["rule"] == rule)
        if lines:
            parts += [explanation, f"{fenced(lines)}\n"]
    return parts


def build_assignment(kind: str, draft: str, rules: list, sources: list, notes: list[str], budget: int | None,
                     advisories: list[dict], section: tuple[int, int] | None = None, *,
                     user_messages: list[tuple[str, str]] | None = None, figures: list[str] | None = None) -> str:
    parts = [REVIEWER_INSTRUCTIONS, KOREAN_WORDING.format(reference=f"`{KOREAN_WORDING_REFERENCE}`")]
    if section:
        parts += [PART_HEADING, PART_TEXT.format(start=section[0], end=section[1])]
        advisories = [item for item in advisories if section[0] <= item["line"] <= section[1]]
    parts += [TOOL_MARK_HEADING, TOOL_MARK_ITEM, *values.detail_item(kind), *values.figure_section(figures or [])]
    parts += [f"Text kind: {kind}\n", f"Reader: {READERS[kind]}\n"]
    parts += flagged_section(advisories)
    parts += named_files("Destination writing rules", rules)
    if user_messages:
        parts += named_files("User messages", user_messages)
    parts += named_files("Sources", sources)
    if notes:
        parts += ["## Author's notes", *[f"{number}. {fenced(note)}\n" for number, note in enumerate(notes, start=1)]]
    if budget is not None:
        parts.append(f"## Length budget\n\nLength budget: {budget} characters. The draft is {len(draft)} characters.\n")
    parts.append(f"## Draft\n\n{fenced(draft)}\n")
    return "\n".join(parts)


def parse_status(stdout: str) -> bool | None:
    for line in reversed(stdout.splitlines()):
        if line.strip():
            try:
                verified = json.loads(line).get("verified")
            except (ValueError, AttributeError):
                return None
            return verified if isinstance(verified, bool) else None
    return None


def parse_result(text: str) -> dict:
    blocks = JSON_FENCE.findall(text)
    candidate = blocks[-1][1] if blocks else text
    try:
        data = json.loads(candidate)
    except ValueError as error:
        raise TextReviewError(f"the reviewer's JSON cannot be parsed: {error}", EXIT_REVIEW_FAILED) from error
    findings = data.get("findings") if isinstance(data, dict) else None
    facts = data.get("over_budget_facts", []) if isinstance(data, dict) else None
    valid = (
        isinstance(findings, list) and isinstance(facts, list) and all(isinstance(fact, str) for fact in facts)
        and all(isinstance(item, dict) and item.get("type") in FINDING_TYPES and isinstance(item.get("quote"), str)
                and isinstance(item.get("reason"), str)
                and (item["type"] != "wording" or (isinstance(item.get("rewrite"), str) and item["rewrite"].strip()))
                for item in findings)
    )
    if not valid:
        raise TextReviewError("the reviewer's JSON lacks the findings structure", EXIT_REVIEW_FAILED)
    return {"findings": findings, "over_budget_facts": facts}


def prepare_folder(work: Path, assignments: list[str]) -> list[tuple[Path, Path]]:
    try:
        started = subprocess.run(["git", "init", "-q", str(work)], capture_output=True, check=False)
        if started.returncode != 0:
            raise ReviewFailure("git init failed for the reviewer's folder", NO_RUNNER)
        pairs = []
        for index, assignment in enumerate(assignments):
            assignment_file = work / f"assignment-{index}.md"
            assignment_file.write_text(assignment, encoding="utf-8")
            pairs.append((assignment_file, work / f"result-{index}.md"))
    except OSError as error:
        raise ReviewFailure(f"cannot prepare the reviewer's folder: {error}", NO_RUNNER) from error
    return pairs


def failure_cause(done: subprocess.CompletedProcess) -> str:
    """Return the last part of the runner's error output and standard output, or say that it gave none."""
    parts = [text.strip()[-FAILURE_TAIL_LIMIT:] for text in (done.stderr, done.stdout) if text and text.strip()]
    return " | ".join(parts) if parts else "the runner gave no output"


def failed_outcome(message: str, runner: dict = NO_RUNNER, cause: str | None = None, reason: str | None = None) -> dict:
    return {"error": message, "cause": cause or classify(message), "runner": runner, **({"reason": reason} if reason else {})}


def pair_statuses(done: subprocess.CompletedProcess, count: int) -> list[dict]:
    """The runner's exit and verified flag of each pair: the call's own for one pair, else each status line it printed."""
    if count == 1:
        return [{"exit": done.returncode, "verified": parse_status(done.stdout)}]
    lines = [line for line in done.stdout.splitlines() if line.strip()]
    if len(lines) != count:
        return [{"exit": done.returncode, "verified": None} for _ in range(count)]
    statuses = []
    for line in lines:
        try:
            code = json.loads(line).get("exit")
        except (ValueError, AttributeError):
            code = None
        statuses.append({"exit": code if isinstance(code, int) else done.returncode, "verified": parse_status(line)})
    return statuses


def pair_causes(done: subprocess.CompletedProcess, statuses: list[dict]) -> list[str]:
    """The runner's error text of each pair: its own error line for each failed pair of a call with several, else the whole output."""
    failed = [index for index, status in enumerate(statuses) if status["exit"] != 0]
    lines = [line.strip()[-FAILURE_TAIL_LIMIT:] for line in done.stderr.splitlines() if line.startswith("role_runner: ")]
    if len(statuses) > 1 and len(lines) == len(failed):
        return [lines[failed.index(index)] if index in failed else "" for index in range(len(statuses))]
    return [failure_cause(done)] * len(statuses)


def read_outcome(result_file: Path, runner: dict) -> dict:
    if not result_file.is_file():
        return failed_outcome("the runner wrote no result file", runner)
    try:
        return {**parse_result(result_file.read_text(encoding="utf-8")), "runner": runner}
    except (TextReviewError, OSError, UnicodeDecodeError) as error:
        return failed_outcome(str(error), runner)


def timeout_outcomes(error: subprocess.TimeoutExpired, pairs: list[tuple[Path, Path]]) -> list[dict]:
    """After the outer deadline: keep each pair whose verified status line the runner already printed, and mark the rest timeout."""
    printed = error.stdout.decode("utf-8", "replace") if isinstance(error.stdout, bytes) else (error.stdout or "")
    lines = [line for line in printed.splitlines() if line.strip()]
    outcomes = []
    for index, (_, result_file) in enumerate(pairs):
        status = pair_statuses(subprocess.CompletedProcess([], 0, lines[index] + "\n", ""), 1)[0] if index < len(lines) else None
        if status and status["exit"] == 0 and status["verified"] is True:
            outcomes.append(read_outcome(result_file, status))
        else:
            outcomes.append(failed_outcome(f"the runner did not finish: {error}", cause=CAUSE_TIMEOUT))
    return outcomes


def run_attempt(args: argparse.Namespace, assignments: list[str], model: str) -> list[dict]:
    """Run the reviewer once over every assignment in one runner call; return one outcome each, a result or a failure with its cause."""
    try:
        work = Path(tempfile.mkdtemp(prefix="text-review-"))
    except OSError as error:
        return [failed_outcome(f"cannot create the reviewer's folder: {error}") for _ in assignments]
    try:
        try:
            pairs = prepare_folder(work, assignments)
        except ReviewFailure as failure:
            return [failed_outcome(str(failure)) for _ in assignments]
        command = [sys.executable, str(Path(args.runner).resolve()), "reviewer", "--model", model, "--timeout", str(args.timeout),
                   *[flag for assignment_file, result_file in pairs
                     for flag in ("--assignment", str(assignment_file), "--result", str(result_file))],
                   *(["--service-tier", args.service_tier] if args.service_tier else []),
                   *[flag for image in getattr(args, "images", []) for flag in ("--image", image)]]
        try:
            done = subprocess.run(command, cwd=work, capture_output=True, text=True,
                                  timeout=args.timeout * RUNNER_TIMEOUT_STAGES + RUNNER_GRACE_SECONDS)
        except subprocess.TimeoutExpired as error:
            return timeout_outcomes(error, pairs)
        except OSError as error:
            return [failed_outcome(f"the runner did not finish: {error}") for _ in assignments]
        statuses = pair_statuses(done, len(pairs))
        causes = pair_causes(done, statuses)
        outcomes = []
        for (_, result_file), status, cause in zip(pairs, statuses, causes):
            if status["exit"] == 0:
                outcomes.append(read_outcome(result_file, status))
            else:
                reason = USAGE_LIMIT_REASON if USAGE_LIMIT_OUTPUT.search(cause) else None
                outcomes.append(failed_outcome(f"the runner exited with {status['exit']}: {cause}", status, reason=reason))
        return outcomes
    finally:
        shutil.rmtree(work, ignore_errors=True)


def positive(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="report patterns decidable from the text alone")
    check.add_argument("--kind", choices=KINDS)
    check.add_argument("--no-ticket-keys", action="store_true")
    check.add_argument("--detail-reason", action="append", default=[], metavar="SENTENCE=REASON",
                       help="keep a detail-values sentence: the exact sentence, an equals sign, and the reason (once per sentence)")
    check.add_argument("--reuse-candidate", action="append", default=[], metavar="NAME",
                       help="require a reason for a compared storage candidate (repeatable)")
    check.add_argument("file")
    review = commands.add_parser("review", help="check, then run a context-free reviewer for pr-description, issue-body, and shared-document")
    review.add_argument("--kind", choices=KINDS, required=True)
    review.add_argument("--draft", required=True)
    review.add_argument("--rules", action="append", default=[])
    review.add_argument("--source", action="append", default=[])
    review.add_argument("--user-message", action="append", default=[], metavar="FILE",
                        help="file containing the user's own words for the completeness pass (repeatable)")
    review.add_argument("--note", action="append", default=[])
    review.add_argument("--budget", type=positive)
    review.add_argument("--no-ticket-keys", action="store_true")
    review.add_argument("--detail-reason", action="append", default=[], metavar="SENTENCE=REASON",
                        help="keep a detail-values sentence: the exact sentence, an equals sign, and the reason (once per sentence)")
    review.add_argument("--model")
    review.add_argument("--service-tier", choices=SERVICE_TIERS, dest="service_tier")
    review.add_argument("--timeout", type=positive, default=DEFAULT_TIMEOUT)
    review.add_argument("--reviews", type=positive, default=DEFAULT_REVIEWS)
    review.add_argument("--runner", default=str(Path(__file__).resolve().with_name("role_runner.py")))
    return parser


def report_digest(text: str) -> str:
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").split("\n")]
    collapsed = [line for index, line in enumerate(lines) if line or index == 0 or lines[index - 1]]
    normalized = "\n".join(collapsed).strip("\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def passed_digest(kind: str | None, draft: str) -> dict:
    return {"final_report_sha256": report_digest(draft)} if kind == FINAL_REPORT_KIND else {}


def emit(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False))


def command_check(args: argparse.Namespace) -> int:
    text = read_input(args.file)
    found, advisories = check_text(text, args.kind, args.no_ticket_keys, detail_reasons_of(args, text))
    if args.reuse_candidate:
        found.extend(finding("missing-reuse-reason", 0, name)
                     for name in missing_reuse_reasons(text, args.reuse_candidate))
    digest = {} if found else passed_digest(args.kind, text)
    emit({"findings": found, "advisories": advisories, **digest})
    return EXIT_FINDINGS if found else EXIT_OK


def command_review(args: argparse.Namespace) -> int:
    draft = read_input(args.draft)
    rules = [(Path(path).name, read_input(path)) for path in args.rules]
    sources = [(Path(path).name, read_input(path)) for path in args.source]
    user_messages = [(Path(path).name, read_input(path)) for path in args.user_message]
    reasons = detail_reasons_of(args, draft)
    found, advisories = check_text(draft, args.kind, args.no_ticket_keys, reasons)
    if found:
        emit({"stage": "check", "findings": found, "advisories": advisories})
        return EXIT_FINDINGS
    if args.kind not in REVIEWED_KINDS:
        emit({"findings": [], "advisories": advisories, "reviewer": REVIEWER_NOT_USED, **passed_digest(args.kind, draft)})
        return EXIT_OK
    model = args.model or REVIEW_MODELS[args.kind]
    base = {"stage": "review", "kind": args.kind, "model": model}
    notes = [*args.note, *kept_detail_notes(draft, args.kind, reasons)]
    images, unreviewed = split_figures(prose_lines(draft), Path(args.draft).resolve().parent)
    args.images = [str(image) for image in images]
    figures = [image.name for image in images]
    base = {**base, **({"unreviewed_figures": unreviewed} if unreviewed else {})}
    assignment = build_assignment(args.kind, draft, rules, sources, notes, args.budget, advisories,
                                  user_messages=user_messages, figures=figures)
    spans = sections(prose_lines(draft), len(draft.splitlines()))

    def part_assignments() -> list[str]:
        return [build_assignment(args.kind, draft, rules, sources, notes, args.budget, advisories, span,
                                 user_messages=user_messages, figures=figures) for span in spans]

    def attempt(assignments: list[str]) -> list[dict]:
        return run_attempt(args, assignments, model)

    with ThreadPoolExecutor(max_workers=args.reviews) as pool:
        outcomes = list(pool.map(lambda _: review_with_retry(attempt, assignment, part_assignments), range(args.reviews)))
    runners = [outcome["runner"] for outcome in outcomes]
    findings = unique(item for outcome in outcomes for item in outcome.get("findings", []))
    facts = unique(fact for outcome in outcomes for fact in outcome.get("over_budget_facts", []))
    errors = [item for outcome in outcomes for item in error_items(outcome)]
    whole_findings = any(outcome.get("findings") and "error" not in outcome for outcome in outcomes)
    limited = bool(errors) and all(outcome.get("reason") == USAGE_LIMIT_REASON for outcome in outcomes if "error" in outcome)
    status = {"runner": runners[0], "runners": runners}
    if whole_findings:
        emit({**base, "findings": findings, "over_budget_facts": facts, **status, **({"errors": errors} if errors else {})})
        return EXIT_FINDINGS
    if limited and not findings:
        emit({**base, "reason": USAGE_LIMIT_REASON, "error": "; ".join(item["error"] for item in errors), **status})
        return EXIT_USAGE_LIMIT
    if errors:
        found = {"findings": findings, "over_budget_facts": facts} if any(outcome.get("partial") for outcome in outcomes) else {}
        emit({**base, "error": "; ".join(item["error"] for item in errors), "cause": shared_cause([item["cause"] for item in errors]),
              "errors": errors, **found, **status})
        return EXIT_REVIEW_FAILED
    emit({**base, "findings": [], "over_budget_facts": facts, **status, **passed_digest(args.kind, draft)})
    return EXIT_OK


def error_items(outcome: dict) -> list[dict]:
    if "errors" in outcome:
        return outcome["errors"]
    return [{"error": outcome["error"], "cause": outcome["cause"]}] if "error" in outcome else []


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return command_check(args) if args.command == "check" else command_review(args)
    except TextReviewError as error:
        print(f"text_review: {error}", file=sys.stderr)
        return error.code


if __name__ == "__main__":
    sys.exit(main())
