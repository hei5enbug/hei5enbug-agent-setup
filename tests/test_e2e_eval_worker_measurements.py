"""Offline checks of the E2E worker model comparison tasks."""

import json
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

E2E = Path(__file__).resolve().parents[1] / "evals/e2e"
TASKS = E2E / "tasks"
sys.path.insert(0, str(E2E))

from harness import graders, records, transcript  # noqa: E402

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


@pytest.mark.parametrize("task_id", ["T153", "T194", "T195", "T196", "T197"])
@pytest.mark.parametrize(("model", "effort", "accepted"), [
    ("claude-opus-5-5", "high", True),
    ("claude-sonnet-5-5", "high", False),
    ("claude-opus-5-5", "medium", False),
    ("claude-opus-5-5", None, False),
    (None, "high", False),
])
def test_candidate_requires_model_and_effort_of_the_completed_worker(tmp_path, task_id, model, effort, accepted):
    """완료한 작업자의 기록에서 지정한 모델과 high 추론 강도를 모두 확인해야 비교에 포함한다."""
    # Given
    (tmp_path / "run.json").write_text(json.dumps({"variant": "worker-opus"}), encoding="utf-8")
    meta = {"toolUseId": "demo-worker", "agentType": "worker"}
    child = {"type": "assistant", "message": {"model": model}, "effort": effort}
    blocks = [
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "demo-worker", "name": "Agent", "input": {"subagent_type": "worker"}},
        ]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "demo-worker", "content": "Completed."},
        ]}},
    ]
    ctx = SimpleNamespace(tasks_root=TASKS, work=tmp_path / "grade/work",
                          view=transcript.build_view(blocks, [{"meta": meta, "events": [child]}]))
    check = runpy.run_path(str(TASKS / "custom" / f"{task_id}.py"))["worker_delegated"]

    # When
    try:
        verdict = check(ctx)
    except RuntimeError as error:
        verdict = error

    # Then
    if accepted:
        assert verdict == (True, "completed claude-opus-5-5 high worker",
                           {"model": "claude-opus-5-5", "effort": "high"})
    else:
        assert getattr(verdict, "no_verdict", False)


def test_claude_record_keeps_the_child_effort_when_present(tmp_path):
    """Claude Code 기록에는 작업자 메타데이터에서 확인한 추론 강도가 남는다."""
    # Given
    folder = tmp_path / "transcripts/subagents"
    folder.mkdir(parents=True)
    (folder / "agent-demo.jsonl").write_text("", encoding="utf-8")
    child = {"toolUseId": "demo-worker", "agentType": "worker", "model": "claude-opus-5-5", "effort": "high"}
    (folder / "agent-demo.meta.json").write_text(json.dumps(child), encoding="utf-8")
    metrics = {"plugin": {"subagent_models": {"worker": "claude-opus-5-5"}}}

    # When
    models = records.run_models(tmp_path, "claude", metrics)

    # Then
    assert models["subagent:worker"] == {"model": "claude-opus-5-5", "effort": "high"}
