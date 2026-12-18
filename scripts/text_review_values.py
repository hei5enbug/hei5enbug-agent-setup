"""The `detail-values` rule of text_review.py: sentences that repeat an exact time, a date, or several numbers."""
from __future__ import annotations

import re
from collections.abc import Mapping

RULE = "detail-values"
DETAIL_KINDS = frozenset({"shared-document", "ticket-comment", "pr-description"})
VALUES_FINDING_MINIMUM = 3
SENTENCE_END = re.compile(r"(?<=[.!?。])\s+")
LIST_START = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
HEADING = re.compile(r"^\s{0,3}#{1,6}\s")
CODE_SPAN = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
LINK_TARGET = re.compile(r"\]\([^)]*\)")
BARE_URL = re.compile(r"https?://\S+")
HTML_TAG = re.compile(r"<[^>\n]+>")
ITEM_REFERENCE = re.compile(
    r"\b[A-Z][A-Z0-9]{1,9}-\d+\b|\\?#\d+\b|\[\d+\]|\b(?:PR|pull request|issue|ticket|page|message)\s+\d+\b", re.IGNORECASE)
VALUE = re.compile(
    r"(?P<second>(?<![\d:])\d{1,2}:\d{2}:\d{2}(?![\d:]))"
    r"|(?P<clock>(?<![\d:])\d{1,2}:\d{2}(?![\d:]))"
    r"|(?P<date>\d{4}-\d{2}-\d{2}|\d{4}/\d{1,2}/\d{1,2}|\d{4}년\s*\d{1,2}월\s*\d{1,2}일)"
    r"|(?P<number>(?<![A-Za-z0-9_.])\d[\d,]*(?:\.\d+)?(?:st|nd|rd|th)?%?)"
)
UNIT = re.compile(r"\s*([A-Za-z]+|[가-힣]+)")
HANGUL = re.compile(r"[가-힣]")
TABLE_DELIMITER_CELL = re.compile(r"^\s*:?-+:?\s*$")
TABLE_CELL_SPLIT = re.compile(r"(?<!\\)\|")
PLURAL_MINIMUM = 3

CHECK_EXPLANATION = (
    "Each line below holds an exact time, a date, or a number that a table, a list, or a figure of the draft may "
    "already show, or that a value in a table or list of the draft repeats. Report it as removable when the "
    "reader does not need the value in the sentence, or when the table, list, or figure already shows it.\n"
)
DETAIL_HEADING = "## Cut item: detail values\n"
DETAIL_ITEM = """\
Also report as removable each sentence, or part of one, that repeats a value a table, a list, or a figure of the \
draft already shows, or that gives a value the reader does not need to decide or act. A value is a number, an exact \
time, a date range, a data cutoff, a duration, or a count. This item takes precedence over the unclear-point rule: \
when a value is unclear or inexact and this item would drop it, report it as removable, never as an open-question or \
missing finding that asks for more detail, and never ask for an exact date, cutoff, or window the reader does not \
need. A period stated in words, such as "through January, except for item B", is enough unless a sentence of the \
draft draws a conclusion from the exact dates; never ask for the period of an excepted item or whether two items \
cover comparable periods. A rule constant such as a threshold, a value an example needs, and a time or count that is itself the subject \
of the text stay in prose where the sentence needs them, even when a table, list, or figure shows the same value. \
An observation window, counting unit, aggregation, or cutoff that another rule requires belongs once where the \
value is shown, in the table, the list, or the caption of the table or figure; report a sentence that repeats it \
elsewhere.
"""
PULL_REQUEST_ITEM = """\
In a pull request description, keep a detailed value only when the changed code does not let the reader confirm it. \
Report as removable a value the diff sets or shows, such as a configured timeout, and never report a value that no \
file in the diff shows, such as a production error rate.
"""
FIGURE_HEADING = "## Attached figures\n"
FIGURE_ITEM = """\
The images attached to this request are the figures the draft references, listed below in the order of the \
attachments. Report as removable each sentence that repeats a value visible in one of them, quoting the sentence.
"""


def detail_item(kind: str) -> list[str]:
    """The reviewer's detail-values cut item for a kind that has a reviewer and this rule."""
    if kind not in DETAIL_KINDS:
        return []
    return [DETAIL_HEADING, DETAIL_ITEM, *([PULL_REQUEST_ITEM] if kind == "pr-description" else [])]


def figure_section(names: list[str]) -> list[str]:
    if not names:
        return []
    return [FIGURE_HEADING, FIGURE_ITEM, "\n".join(f"{number}. {name}" for number, name in enumerate(names, start=1)) + "\n"]


def table_cells(line: str) -> list[str]:
    """The cells of a table row, ignoring one leading and one trailing pipe."""
    text = line.strip()
    text = text[1:] if text.startswith("|") else text
    text = text[:-1] if text.endswith("|") and not text.endswith("\\|") else text
    return TABLE_CELL_SPLIT.split(text)


def is_delimiter_row(line: str) -> bool:
    return "|" in line and all(TABLE_DELIMITER_CELL.match(cell) for cell in table_cells(line))


def is_table_row(line: str) -> bool:
    """Whether a line continues a table: it holds a cell separator and starts no heading, list, or quote."""
    stripped = line.strip()
    return "|" in stripped and not (HEADING.match(line) or LIST_START.match(line) or stripped.startswith(">"))


def table_numbers(lines: list[tuple[int, str]]) -> set[int]:
    """The line numbers of the draft's tables: a header row, a delimiter row of the same width, and the rows after them."""
    found: set[int] = set()
    index = 0
    while index + 1 < len(lines):
        (first, header), (second, delimiter) = lines[index], lines[index + 1]
        if (second == first + 1 and "|" in header and is_delimiter_row(delimiter)
                and len(table_cells(header)) == len(table_cells(delimiter))):
            end = index + 2
            while end < len(lines) and lines[end][0] == lines[end - 1][0] + 1 and is_table_row(lines[end][1]):
                end += 1
            found.update(number for number, _ in lines[index:end])
            index = end
        else:
            index += 1
    return found


def paragraphs(lines: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """Return each paragraph's first line number and text, leaving out headings, tables, lists, quotes, and indented blocks."""
    found: list[tuple[int, list[str]]] = []
    current: list[str] | None = None
    in_list = False
    in_table = table_numbers(lines)
    for number, line in lines:
        stripped = line.strip()
        if not stripped:
            current = None
            continue
        indented = line[0].isspace()
        if LIST_START.match(line):
            current, in_list = None, True
        elif number in in_table or HEADING.match(line) or stripped.startswith(("|", ">")):
            current, in_list = None, False
        elif indented and (in_list or current is None):
            current = None
        else:
            if current is None:
                current = []
                found.append((number, current))
            in_list = False
            current.append(stripped)
    return [(number, " ".join(parts)) for number, parts in found]


def plain_sentence(sentence: str) -> str:
    """The sentence without images, link targets, bare URLs, code spans, HTML tags, and ticket or item numbers."""
    for pattern in (IMAGE, LINK_TARGET, BARE_URL, HTML_TAG, ITEM_REFERENCE):
        sentence = pattern.sub(" ", sentence)
    return CODE_SPAN.sub(" ", sentence)


def sentences(lines: list[tuple[int, str]]) -> list[tuple[int, str]]:
    return [(number, sentence.strip()) for number, text in paragraphs(lines)
            for sentence in SENTENCE_END.split(text) if sentence.strip()]


def normalize_unit(unit: str) -> str:
    lowered = unit.lower()
    return lowered[:-1] if lowered.endswith("s") and len(lowered) >= PLURAL_MINIMUM else lowered


def values(text: str) -> list[tuple[str, str, str]]:
    """Return each value as its kind (second, clock, date, or number), its text, and its unit for a number."""
    found = []
    for match in VALUE.finditer(text):
        kind = match.lastgroup
        token = match.group(0)
        unit = ""
        if kind == "number":
            token = token.replace(",", "")
            following = UNIT.match(text, match.end())
            if token.endswith("%"):
                unit = "%"
            else:
                unit = normalize_unit(following.group(1)) if following else ""
        found.append((kind, token, unit))
    return found


def same_unit(first: str, second: str) -> bool:
    if not first or not second:
        return False
    if HANGUL.search(first) and HANGUL.search(second):
        return first.startswith(second) or second.startswith(first)
    return first == second


def shown_values(lines: list[tuple[int, str]]) -> list[tuple[str, str, str]]:
    """The values the draft's tables and list items show."""
    shown = []
    in_table = table_numbers(lines)
    for number, line in lines:
        if number in in_table or line.strip().startswith("|") or LIST_START.match(line):
            shown += values(plain_sentence(line))
    return shown


def repeats(value: tuple[str, str, str], shown: list[tuple[str, str, str]]) -> bool:
    kind, token, unit = value
    return any(other[0] == kind and other[1] == token and (kind != "number" or same_unit(unit, other[2])) for other in shown)


def is_finding(found: list[tuple[str, str, str]]) -> bool:
    kinds = {kind for kind, _, _ in found}
    return "second" in kinds or {"date", "clock"} <= kinds or len(found) >= VALUES_FINDING_MINIMUM


def item(number: int, sentence: str) -> dict:
    return {"rule": RULE, "line": number, "text": sentence}


def detail_values(lines: list[tuple[int, str]], reasons: Mapping[str, str]) -> tuple[list[dict], list[dict], list[tuple[str, str]]]:
    """Return the findings, the advisories, and the (sentence, reason) pairs of findings the author cleared with a reason."""
    shown = shown_values(lines)
    findings: list[dict] = []
    advisories: list[dict] = []
    cleared: list[tuple[str, str]] = []
    for number, sentence in sentences(lines):
        found = values(plain_sentence(sentence))
        if is_finding(found):
            if sentence in reasons:
                cleared.append((sentence, reasons[sentence]))
            else:
                findings.append(item(number, sentence))
        elif any(repeats(value, shown) for value in found):
            advisories.append(item(number, sentence))
    return findings, advisories, cleared


def parse_reasons(raw: list[str], lines: list[tuple[int, str]]) -> dict[str, str]:
    """Map each draft sentence to its reason from `<exact sentence>=<reason>` arguments; raise ValueError on a misuse.

    The argument and the draft sentence are compared with their whitespace collapsed, and the draft sentence stays the key.
    """
    known: dict[str, list[str]] = {}
    for _, sentence in sentences(lines):
        originals = known.setdefault(" ".join(sentence.split()), [])
        if sentence not in originals:
            originals.append(sentence)
    ordered = sorted(known, key=len, reverse=True)
    reasons: dict[str, str] = {}
    for argument in raw:
        normalized = " ".join(argument.split())
        folded = next((candidate for candidate in ordered if normalized.startswith(candidate + "=")), None)
        if folded is None:
            raise ValueError(f"--detail-reason names no sentence of the draft, in the form <exact sentence>=<reason>: {argument[:80]}")
        reason = normalized[len(folded) + 1:].strip()
        if not reason:
            raise ValueError(f"--detail-reason gives an empty reason for: {folded[:80]}")
        if any(sentence in reasons for sentence in known[folded]):
            raise ValueError(f"--detail-reason is given twice for: {folded[:80]}")
        reasons.update({sentence: reason for sentence in known[folded]})
    return reasons


def reason_notes(cleared: list[tuple[str, str]]) -> list[str]:
    return [f"The author kept this sentence with detail values: {sentence} Reason: {reason}" for sentence, reason in cleared]
