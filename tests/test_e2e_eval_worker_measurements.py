"""Offline checks of the E2E worker model comparison tasks."""

import json
import re
import runpy
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

E2E = Path(__file__).resolve().parents[1] / "evals/e2e"
TASKS = E2E / "tasks"
sys.path.insert(0, str(E2E))

from harness import graders, records, transcript  # noqa: E402

APPLY = runpy.run_path(str(TASKS / "reference/worker_measurements.py"))["apply"]
OPEN_HARD = {"T282": "M11", "T283": "M12", "T284": "M13"}


def test_작업자_평가에는_다섯_기준과_숨은_검사가_있다():
    """최초 과제는 다섯 구현 기준을 모두 다루고 후속 과제도 숨은 검사를 필수로 실행한다."""
    # given
    expected_cases = {"M02", "M03", "M04", "M10"}
    expected_criteria = {"several-components", "public-contract", "security", "concurrency", "hook-or-guard-change"}

    # when
    initial = [graders.load_task(TASKS, f"T{number}") for number in range(194, 198)]
    follow_up = [graders.load_task(TASKS, task_id) for task_id in OPEN_HARD]

    measured = {path.stem for path in TASKS.glob("T*.json") if json.loads(path.read_text()).get("worker_criteria")}

    # then
    assert len(measured) <= 10
    assert measured == {task["id"] for task in initial + follow_up}
    assert {task["measurement_case"] for task in initial} == expected_cases
    assert {label for task in initial for label in task["worker_criteria"]} == expected_criteria
    assert {task["id"]: task["measurement_case"] for task in follow_up} == OPEN_HARD
    assert all(task["worker_criteria"] and set(task["worker_criteria"]) <= expected_criteria for task in follow_up)
    for task in initial + follow_up:
        source = TASKS / task["hidden_tests"]["source"]
        checks = [check for check in task["checks"] if check.get("suite") == "hidden"]
        assert checks and all(check["required"] for check in checks)
        assert {path.name for path in source.glob("test_*.py")} == {name for check in checks for name in check["files"]}


@pytest.mark.parametrize("readme", [
    E2E / "README.md",
    E2E.parents[1] / "docs/ko/evals/e2e/README.ko.md",
], ids=["english", "korean"])
def test_open_hard_cases_are_listed_once_in_each_readme(readme):
    """새 과제는 영어와 한국어 README에 각각 한 번씩 같은 픽스처 ID로 등록한다."""
    # given
    contents = readme.read_text(encoding="utf-8")

    # when
    rows = re.findall(r"^\| (T28[2-4]) \| (M\d+) \|", contents, re.MULTILINE)

    # then
    assert sorted(rows) == sorted(OPEN_HARD.items())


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


@pytest.mark.parametrize(("task_id", "check_id", "trap"), [
    ("T282", "delivery-wait", "test_legacy_checkpoint_keeps_deferrals_and_filters_the_wait"),
    ("T283", "approval-shortcut", "test_mixed_batch_resumes_with_only_real_requests_in_wait"),
    ("T284", "quiet-selection", "test_quiet_preserves_selection_error_status_and_audit"),
])
@pytest.mark.parametrize("example", ["untouched", "naive", "reference"])
def test_open_hard_graders_require_the_full_behavior(tmp_path, task_id, check_id, trap, example):
    """숨은 검사는 기존 테스트를 통과한 표면적인 수정도 탈락시키고 완전한 수정만 통과시킨다."""
    # given
    task = graders.load_task(TASKS, task_id)
    repo = tmp_path / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    reference = TASKS / "reference" / task_id
    if example == "reference":
        subprocess.run([sys.executable, str(reference / "apply.py"), str(repo)], check=True)
    elif example == "naive":
        graders.git(repo, "apply", "--unidiff-zero", str(reference / "naive.patch"))
    view = {"delegations": [{"class": "implementation", "kind": "agent", "type": "worker", "completed": True}]}

    # when
    grade = graders.grade_run(task, repo, base, view, TASKS, tmp_path / "grade")

    # then
    checks = {check["id"]: check for check in grade["checks"]}
    hidden = checks[check_id]["data"]
    assert hidden["errors"] == hidden["skipped"] == 0
    assert checks["regressions"]["data"]["passed"] > 0
    assert grade["success"] == (example == "reference"), grade["checks"]
    assert {name for name, check in checks.items() if not check["passed"]} == (
        set() if example == "reference" else {check_id}
    )
    if example == "naive":
        assert hidden["passed"] > 0
        assert any(f"::{trap}" in node for node in hidden["failing"])


@pytest.mark.parametrize("task_id", ["T153", "T194", "T195", "T196", "T197", *OPEN_HARD])
@pytest.mark.parametrize(("variant", "model", "effort", "accepted"), [
    ("worker-opus", "claude-opus-5-6", "high", True),
    ("worker-sonnet", "claude-sonnet-5-6", "high", True),
    ("worker-opus", "claude-sonnet-5-6", "high", False),
    ("worker-sonnet", "claude-opus-5-6", "high", False),
    ("worker-opus", "claude-opus-5-6", "medium", False),
    ("worker-opus", "claude-opus-5-6", None, False),
    ("worker-opus", None, "high", False),
])
def test_candidate_requires_model_and_effort_of_the_completed_worker(tmp_path, task_id, variant, model, effort, accepted):
    """완료한 작업자의 기록에서 지정한 모델과 high 추론 강도를 모두 확인해야 비교에 포함한다."""
    # Given
    (tmp_path / "run.json").write_text(json.dumps({"variant": variant}), encoding="utf-8")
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
        assert verdict == (True, f"completed {model} high worker", {"model": model, "effort": "high"})
    else:
        assert getattr(verdict, "no_verdict", False)


def test_claude_record_keeps_the_child_effort_when_present(tmp_path):
    """Claude Code 기록에는 작업자 메타데이터에서 확인한 추론 강도가 남는다."""
    # Given
    folder = tmp_path / "transcripts/subagents"
    folder.mkdir(parents=True)
    (folder / "agent-demo.jsonl").write_text("", encoding="utf-8")
    child = {"toolUseId": "demo-worker", "agentType": "worker", "model": "claude-opus-5-6", "effort": "high"}
    (folder / "agent-demo.meta.json").write_text(json.dumps(child), encoding="utf-8")
    metrics = {"plugin": {"subagent_models": {"worker": "claude-opus-5-6"}}}

    # When
    models = records.run_models(tmp_path, "claude", metrics)

    # Then
    assert models["subagent:worker"] == {"model": "claude-opus-5-6", "effort": "high"}
