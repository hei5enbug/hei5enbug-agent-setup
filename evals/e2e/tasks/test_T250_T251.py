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


@pytest.mark.parametrize(("paragraph", "expected"), [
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
])
def test_reason_grader_replays_cause_and_constraint(tmp_path, paragraph, expected):
    """문서 채점은 이전 도구가 쉼표를 출력한 원인과 JSON의 제약을 모두 요구한다."""
    # given
    task, repo, base = materialize(tmp_path, "T250", reference=True)
    (repo / "docs/note-lines.md").write_text(
        f"# Note lines\n\n{paragraph}\n",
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
