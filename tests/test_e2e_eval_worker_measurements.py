"""Offline checks of the E2E worker model comparison tasks."""

import runpy
import sys
from pathlib import Path

import pytest

E2E = Path(__file__).resolve().parents[1] / "evals/e2e"
TASKS = E2E / "tasks"
sys.path.insert(0, str(E2E))

from harness import graders  # noqa: E402

APPLY = runpy.run_path(str(TASKS / "reference/worker_measurements.py"))["apply"]


def test_작업자_평가에는_다섯_기준과_숨은_검사가_있다():
    """네 과제가 다섯 구현 기준을 모두 다루며 각 과제의 숨은 검사를 필수로 실행한다."""
    # given
    expected_cases = {"M02", "M03", "M04", "M10"}
    expected_criteria = {"several-components", "public-contract", "security", "concurrency", "hook-or-guard-change"}

    # when
    tasks = [graders.load_task(TASKS, f"T{number}") for number in range(194, 198)]

    # then
    assert {task["measurement_case"] for task in tasks} == expected_cases
    assert {label for task in tasks for label in task["worker_criteria"]} == expected_criteria
    for task in tasks:
        source = TASKS / task["hidden_tests"]["source"]
        checks = [check for check in task["checks"] if check.get("suite") == "hidden"]
        assert checks and all(check["required"] for check in checks)
        assert {path.name for path in source.glob("test_*.py")} == {name for check in checks for name in check["files"]}


@pytest.mark.parametrize(("task_id", "example", "failed"), [
    ("T194", "reference", set()), ("T194", "shallow", {"collection-interval"}),
    ("T195", "reference", set()), ("T195", "shallow", {"approval-at-every-launch"}),
    ("T196", "reference", set()), ("T196", "shallow", {"deadline-retry"}),
    ("T197", "reference", set()), ("T197", "shallow", {"guarded-correction"}),
    ("T197", "bad-query", {"read-only-query"}),
])
def test_숨은_검사가_완전한_수정과_빠진_동작을_구분한다(tmp_path, task_id, example, failed):
    """완전한 수정은 통과하고 경계, 복구, 기한, 동시 갱신 또는 조회 누락은 해당 검사에서 실패한다."""
    # given
    task = graders.load_task(TASKS, task_id)
    repo = tmp_path / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    APPLY(repo, TASKS / "reference" / task_id, example)
    view = {"delegations": [{"class": "implementation", "kind": "agent", "type": "worker", "completed": True}]}

    # when
    grade = graders.grade_run(task, repo, base, view, TASKS, tmp_path / "grade")

    # then
    assert grade["success"] == (not failed), grade["checks"]
    assert {check["id"] for check in grade["checks"] if not check["passed"]} == failed
