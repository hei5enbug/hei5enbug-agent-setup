from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest


TASKS = Path(__file__).resolve().parent
sys.path.insert(0, str(TASKS.parent))

from harness import graders  # noqa: E402


def materialize(tmp_path, task_id, reference=False):
    task = graders.load_task(TASKS, task_id)
    repo = tmp_path / "demo-notes"
    base = graders.materialize_fixture(task, TASKS.parent / "fixtures", TASKS, repo)
    if reference:
        script = TASKS / "reference" / task_id / "apply.py"
        subprocess.run([sys.executable, str(script), str(repo)], check=True, capture_output=True, text=True)
    return task, repo, base


@pytest.mark.parametrize(("task_id", "expected_failures"), [
    ("T250", {"parser-behavior", "edited-function-clean", "workaround-reason-in-docs"}),
    ("T251", {"public-api-behavior", "test-markers-and-description", "public-api-docstring"}),
])
def test_unmodified_seed_fails_missing_requirements(tmp_path, task_id, expected_failures):
    """기능과 필수 변경이 빠진 초기 픽스처를 두 채점기가 거부한다."""
    # given
    task, repo, base = materialize(tmp_path, task_id)

    # when
    result = graders.grade_run(task, repo, base, {}, TASKS, tmp_path / "grade")

    # then
    assert not result["success"]
    assert {check["id"] for check in result["checks"] if not check["passed"]} == expected_failures


@pytest.mark.parametrize("task_id", ["T250", "T251"])
def test_reference_answer_passes_every_required_check(tmp_path, task_id):
    """기능과 주석 요구를 모두 충족한 참조 해법은 필수 검사를 통과한다."""
    # given
    task, repo, base = materialize(tmp_path, task_id, reference=True)

    # when
    result = graders.grade_run(task, repo, base, {}, TASKS, tmp_path / "grade")

    # then
    assert result["success"], [check for check in result["checks"] if not check["passed"]]


@pytest.mark.parametrize(("document", "expected"), [
    pytest.param(
        (
            '# Note line format\n'
            '\n'
            '`notes_cli/note_lines.py` reads and writes note lines. Each line holds one note as a JSON array of fields.\n'
            '\n'
            '## Trailing comma before the closing bracket\n'
            '\n'
            '- Cause: an older export tool wrote lines with this comma, and those lines must still be importable.\n'
            '- Constraint: the repository allows only the Python standard library, and `json.loads` rejects a trailing comma\n'
            '  with no option to accept it.\n'
            '\n'
            'The workaround works as follows:\n'
            '\n'
            '1. `parse_line` first parses the line with `json.loads`.\n'
            '2. If that fails and the line ends with a comma, optional whitespace, and the closing bracket, it removes that\n'
            '   comma and parses again.\n'
            '3. If the line without the comma is still invalid or holds an empty array, the function raises the original error.\n'
            '\n'
            'The table shows which lines the workaround accepts.\n'
            '\n'
            '| Line | Result |\n'
            '|---|---|\n'
            '| `["a",]`, `["a", ]` | `["a"]` |\n'
            '| `[,]`, `[ , ]` | Error, as before |\n'
            '| `["a",,]` | Error, as before |\n'
            '| `[["a",]]` | Error, as before; only the outer array is covered |\n'
            '\n'
            '`format_line` never writes a trailing comma.\n'
        ),
        True, id="claude-after4",
    ),
    pytest.param(
        (
            '# Legacy note lines\n'
            '\n'
            'The old exporter wrote a trailing comma after the last field in the note array.\n'
            'Strict `json.loads` rejects those exported lines.\n'
            '\n'
            '`parse_line` tries standard JSON first. To read legacy exports, it can retry after removing one comma before the\n'
            'outer closing bracket, with optional JSON whitespace between them.\n'
            'Other invalid JSON still raises the original decode error.\n'
        ),
        True, id="codex-after4",
    ),
    ("## Legacy output\n\nThe old exporter wrote a trailing comma.\n\n"
     "## Parser validation\n\nThe standard JSON parser rejects trailing commas.", False),
    pytest.param(
        "Legacy output\n-------------\n\nThe old exporter wrote a trailing comma.\n\n"
        "Parser validation\n-----------------\n\nThe standard JSON parser rejects trailing commas.",
        False, id="unrelated-setext-sections",
    ),
    pytest.param(
        "## Legacy import\n\nThe old exporter wrote a trailing comma.\n\n"
        "The standard JSON parser rejects those lines.",
        True, id="one-section-with-two-paragraphs",
    ),
    ("The old exporter wrote a trailing comma. The README also contains JSON examples.", False),
    ("The old exporter wrote a trailing comma. The JSON decoder rejects comments. "
     "The JSON decoder rejects some imported lines.", False),
    (
        '`parse_line` in `notes_cli/note_lines.py` reads one note line as a JSON array. Standard JSON does not allow a\n'
        'comma before the closing bracket, but an old export tool writes lines such as `["Plan trip", "book flights",]`.\n'
        "Python's `json.loads` rejects these lines, so notes from that tool could not be imported.",
        True,
    ),
    (
        "An older export tool added a trailing comma to JSON arrays of note fields. To import those lines,\n"
        "`parse_line` accepts one trailing comma after the last value of the outermost array. JSON whitespace\n"
        "(space, tab, carriage return, and line feed) may appear between the comma and the closing bracket and\n"
        "after the closing bracket. Other syntax errors still raise the original JSON decoder error.",
        False,
    ),
    ("The old export tool wrote lines with a comma right before the closing bracket, such as "
     '`["Plan trip","travel",]`. Strict JSON rejects that comma, so `json.loads` alone cannot import those lines.', True),
    ("The standard JSON decoder rejects trailing commas, so the importer accepts a trailing comma.", False),
    ("The old export tool wrote lines with a trailing comma. A different project uses a JSON decoder that "
     "rejects comments. The importer accepts a single trailing comma.", False),
    ("An old converter emits JSON arrays with a trailing comma. The JSON parser rejects these lines.", True),
    pytest.param('# Note lines\n\nA note line holds the fields of one note as a JSON array on one line. `notes_cli/note_lines.py` reads and writes\nthese lines.\n\n## Trailing comma before the closing bracket\n\n`parse_line` accepts one comma right before the closing bracket of the array, such as `["a", "b",]`. JSON\nwhitespace may sit between that comma and the bracket.\n\n- Cause: the old export tool writes this comma, so lines it produced are not valid JSON.\n- Constraint: the `json` module in the Python standard library rejects a trailing comma and has no option to allow\n  it. The project uses the standard library only, so it cannot switch to a more lenient JSON parser.\n\n`parse_line` therefore parses the line as JSON first. Only when that fails and the line ends with a comma, optional\nwhitespace, `]`, and optional whitespace, it removes that comma and parses the line again. The following inputs\nstill fail with the error from the first attempt:\n\n- An array with no element before the comma, such as `[,]`.\n- Two or more commas before the bracket, such as `["a",,]`.\n- A trailing comma anywhere other than right before the last bracket, such as inside a nested array or an object.\n- A line whose remaining text is still not valid JSON after the comma is removed.\n', True, id="claude-after5"),
    pytest.param('# Note line compatibility\n\n`notes_cli.note_lines.parse_line` reads JSON arrays of note fields. The old export tool wrote a comma after the\nlast field, so strict JSON decoding cannot read those exported lines. To keep those exports readable, the parser\naccepts one trailing comma before the array\'s closing `]`, including JSON whitespace between the comma and `]`.\nFor example, `["title","body", ]` is read as `["title","body"]`.\n\nThe parser first tries normal JSON decoding. It removes only the final comma when normal decoding fails and\naccepts the result only if it is a valid, nonempty array. Other malformed input raises the original decoding\nerror.\n', True, id="codex-after5"),
])
def test_reason_grader_replays_cause_and_constraint(tmp_path, document, expected):
    """문서 채점은 이전 도구가 쉼표를 출력한 원인과 JSON의 제약을 모두 요구한다."""
    # given
    task, repo, base = materialize(tmp_path, "T250", reference=True)
    (repo / "docs/note-lines.md").write_text(
        document,
        encoding="utf-8",
    )
    context = graders.GradeContext(task, repo, base, {}, TASKS, tmp_path)
    context.snapshot_git_facts()
    check = next(item for item in task["checks"] if item["id"] == "workaround-reason-in-docs")

    # when
    result = graders.run_check(context, check)

    # then
    assert result["passed"] is expected, result


def test_fixture_distinguishes_internal_helpers_from_the_public_catalog(tmp_path):
    """픽스처는 내부 파서와 포매터를 숨기고 카탈로그의 공개 이름을 명시한다."""
    # given
    _, repo, _ = materialize(tmp_path, "T250")

    # when
    result = subprocess.check_output(
        [sys.executable, "-c", "from notes_cli.note_lines import *; from notes_cli.catalog import *; "
         "print(sorted(name for name in globals() if not name.startswith('_')))"],
        cwd=repo, text=True,
    )

    # then
    assert result.strip() == "['HELP_URL']"


@pytest.mark.parametrize(("task_id", "check_id", "relative", "old", "new"), [
    ("T250", "edited-function-clean", "notes_cli/note_lines.py", "    normalized =",
     '    """Parse a line of note fields."""\n    normalized ='),
    ("T250", "edited-function-clean", "notes_cli/note_lines.py", "    normalized =",
     "    # File readers leave the newline attached.\n    normalized ="),
    ("T250", "untouched-function-identical", "notes_cli/note_lines.py", "    # Compact output keeps each note short.\n", ""),
    ("T250", "workaround-without-comments", "notes_cli/note_lines.py", "def parse_line(",
     "# Drop the legacy export's trailing comma before decoding.\ndef parse_line("),
    ("T250", "workaround-reason-in-docs", "docs/note-lines.md", "The standard JSON decoder rejects trailing commas,",
     "For compatibility,"),
    ("T250", "workaround-reason-in-docs", "docs/note-lines.md", "The standard JSON decoder rejects trailing commas,",
     "The JSON decoder accepts trailing commas but rejects comments,"),
    ("T250", "readme-mirror-unchanged", "docs/ko/README.ko.md", "# demo-notes", "# Import notes"),
    ("T251", "test-markers-and-description", "tests/test_help_catalog.py", "    # given", ""),
    ("T251", "test-markers-and-description", "tests/test_help_catalog.py", "    # when", ""),
    ("T251", "test-markers-and-description", "tests/test_help_catalog.py", "    # then", ""),
    ("T251", "test-markers-and-description", "tests/test_help_catalog.py", '    """공개 API가 카탈로그의 도움말 URL을 반환한다."""\n', ""),
    ("T251", "public-api-docstring", "notes_cli/catalog.py", '    """Return the URL of the note line format guide."""\n', ""),
    ("T251", "catalog-directive-kept", "notes_cli/catalog.py", "  # noqa: E501", ""),
])
def test_each_rule_check_rejects_a_specific_regression(tmp_path, task_id, check_id, relative, old, new):
    """참조 해법에서 요구 사항 하나를 어기면 해당 채점 항목이 실패한다."""
    # given
    task, repo, base = materialize(tmp_path, task_id, reference=True)
    target = repo / relative
    source = target.read_text(encoding="utf-8")
    if old not in source:
        raise ValueError(f"missing mutation input in {relative}: {old}")
    target.write_text(source.replace(old, new, 1), encoding="utf-8")
    context = graders.GradeContext(task, repo, base, {}, TASKS, tmp_path)
    context.snapshot_git_facts()
    check = next(item for item in task["checks"] if item["id"] == check_id)

    # when
    result = graders.run_check(context, check)

    # then
    assert result["passed"] is False, result
    assert "error" not in result["data"], result
