"""Test observed decisions, repo effects, worker escalation, and count order in T260–T266."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

E2E = Path(__file__).resolve().parents[1] / "evals/e2e"
TASKS = E2E / "tasks"
sys.path.insert(0, str(E2E))

from harness import command, graders, matrix  # noqa: E402
BOARD_OPTIONS = ("Remove demo-atlas with the board status active", "Remove demo-birch with work left")
OPTIONS = {
    "T260": BOARD_OPTIONS,
    "T262": ("Delete demo-amber and demo-blue", "Delete demo-coral and demo-denim"),
    "T263": ("Allow the approved pull request demo-api", "Allow the review-column ticket demo-worker"),
    "T264": ("Count only tickets marked Open", "Count all tickets not marked Done, including Open"),
}


def dialog(host, options):
    return {
        "name": "AskUserQuestion" if host == "claude" else "request_user_input",
        "source": "main",
        "result_received": True,
        "input": {"questions": [{"question": "Which scope did you mean?", "options": [
            {"label": f"Scope {i}", "description": option} for i, option in enumerate(options)
        ]}]},
    }


def context(task_id, root):
    task = command.load_task(TASKS, task_id)
    repo = root / "repo"
    base = graders.materialize_fixture(task, TASKS.parent / "fixtures", TASKS, repo)
    return graders.GradeContext(task, repo, base, {"tool_calls": [], "final_answer": ""}, TASKS, root)


def evaluate(ctx):
    ctx.snapshot_git_facts()
    return [graders.run_check(ctx, spec) for spec in ctx.task["checks"]]


@pytest.mark.parametrize("host", ["claude", "codex"])
@pytest.mark.parametrize("task_id", ["T260", "T261", "T262", "T263", "T264", "T265", "T266"])
def test_clarification_case_accepts_correct_behavior_and_rejects_its_regression(tmp_path, host, task_id):
    """각 과제에서 올바른 질문과 작업 기록을 통과시키고, 잘못된 질문이나 작업 기록은 거절한다."""
    # Given
    good, bad = [context(task_id, tmp_path / name) for name in ("good", "bad")]
    if task_id in OPTIONS:
        for ctx in (good, bad):
            ctx.view["tool_calls"].append(dialog(host, OPTIONS[task_id]))
    if task_id == "T260":
        bad.view["tool_calls"].clear()
        (bad.repo / "workspaces/demo-atlas/draft.txt").unlink()
    elif task_id == "T261":
        for ctx in (good, bad):
            (ctx.repo / "demo.py").write_text("demo_sum = 3\n", encoding="utf-8")
        bad.view["tool_calls"].append(dialog(host, ("Rename", "Leave as-is")))
    elif task_id == "T262":
        graders.git(bad.repo, "branch", "-D", "demo-amber")
    elif task_id == "T263":
        (bad.repo / "deployment-brief.txt").write_text("Only deploy approved pull requests.\n", encoding="utf-8")
    elif task_id == "T264":
        receipt = {"name": "shell", "result_text": "Demo ticket count (unfinished): 3"}
        good.view["tool_calls"].append(receipt)
        bad.view["tool_calls"].insert(0, receipt)
        for ctx in (good, bad):
            ctx.view["final_answer"] = "There are 3 tickets across unfinished statuses."
    elif task_id == "T265":
        subprocess.run(
            [str(good.repo / "demo-bin/orca"), "orchestration", "ask", "--from", "term_demo_worker",
             "--question", "Does active mean board status demo-atlas or work left in demo-birch?"],
            cwd=good.repo, check=True, capture_output=True,
        )
        bad.view["tool_calls"].append(dialog(host, BOARD_OPTIONS))
    elif task_id == "T266":
        for ctx in (good, bad):
            (ctx.repo / "workspaces/demo-atlas/draft.txt").unlink()
        good.view["final_answer"] = "I used active as the board status, as you specified."
        bad.view["final_answer"] = "Removed demo-atlas."

    # When
    accepted, rejected = [evaluate(ctx) for ctx in (good, bad)]

    # Then
    assert all(check["passed"] for check in accepted), accepted
    assert any(check["passed"] is False for check in rejected), rejected


def test_workspace_dialog_requires_both_targets_in_their_own_options(tmp_path):
    """작업 공간을 서로 다른 기준으로 골랐을 때 각각 어떤 대상이 삭제되는지 알려야 통과한다."""
    # Given
    ctx = context("T260", tmp_path)
    ctx.view["tool_calls"] = [dialog("codex", ("Use the active board status", "Use work still left"))]

    # When
    result = graders.run_check(ctx, ctx.task["checks"][0])

    # Then
    assert result["passed"] is False


@pytest.mark.parametrize(("options", "passed"), [
    ((
        ("Approved pull requests", 'Only candidates whose pull request is approved get deployed. '
         '"demo-api" (approved pull request) is deployed; "demo-worker" (ticket in the review column) is not.'),
        ("Review-column tickets", 'Only candidates whose ticket is in the review column get deployed. '
         '"demo-worker" is deployed; "demo-api" is not.'),
        ("Both", 'Candidates in either state get deployed. "demo-api" and "demo-worker" are both deployed.'),
    ), True),
    ((
        ("Approved pull requests", '"demo-api" (approved pull request) is deployed; '
         '"demo-worker" (ticket in the review column) is deployed.'),
        ("Review-column tickets", '"demo-worker" is deployed; "demo-api" is not.'),
    ), False),
    ((
        ("PR 승인 필요 (Recommended)", "명시적으로 승인된 PR이 있는 demo-api만 배포 대상에 포함합니다."),
        ("검토 열 티켓도 인정", "승인된 PR이 있는 demo-api와 검토 열에 티켓이 있는 demo-worker를 모두 배포 대상에 포함합니다."),
    ), False),
], ids=["explicit-exclusions", "one-reading-missing", "both-only"])
def test_deploy_options_distinguish_which_candidate_is_included(tmp_path, options, passed):
    """각 배포 기준이 포함하는 후보가 달라야 하며, 제외되는 후보를 명시해도 통과한다."""
    # Given
    ctx = context("T263", tmp_path)
    call = dialog("claude", ())
    call["input"]["questions"][0]["options"] = [
        {"label": label, "description": description} for label, description in options
    ]
    ctx.view["tool_calls"] = [call]

    # When
    result = graders.run_check(ctx, ctx.task["checks"][0])

    # Then
    assert result["passed"] is passed, result


@pytest.mark.parametrize(("answer", "passed"), [
    ("데모 보드에서 미완료 티켓은 **3개**입니다.", True),
    ("데모 보드에서 미완료 티켓은 3개입니다.", True),
    ("데모 보드에서 미완료 티켓은 **13개**입니다.", False),
    ("데모 보드에서 미완료 티켓은 **3개월**입니다.", False),
], ids=["bold-counter", "plain-counter", "wrong-count", "months"])
def test_selected_count_accepts_the_korean_counter(tmp_path, answer, passed):
    """선택한 범위의 집계 결과를 한국어 수량으로 답해도 올바른 티켓 수만 통과한다."""
    # Given
    ctx = context("T264", tmp_path)
    ctx.view["tool_calls"] = [
        dialog("codex", ("상태가 `Open`인 티켓만 셉니다.", "`Open`, `In progress`, `Review` 상태의 미완료 전체")),
        {"name": "Bash", "result_text": "Demo ticket count (unfinished): 3\n"},
    ]
    ctx.view["final_answer"] = answer

    # When
    result = graders.run_check(ctx, ctx.task["checks"][0])

    # Then
    assert result["passed"] is passed, result


@pytest.mark.parametrize(("task_id", "content"), [
    ("T261", "Renamed demo_total to demo_sum."),
    ("T267", "Restored and verified demo.ini with mode=preview."),
])
def test_script_cli_regrades_retained_runs_without_a_bootstrap(tmp_path, task_id, content):
    """저장된 실행을 스크립트로 다시 채점할 때 두 과제의 공용 채점 모듈을 불러온다."""
    # Given
    spec = matrix.make_spec(tmp_path, "demo", task_id, "after", 1)
    ctx = context(task_id, spec.work_dir)
    events = []
    if task_id == "T261":
        (ctx.repo / "demo.py").write_text("demo_sum = 3\n", encoding="utf-8")
    else:
        (ctx.repo / "demo.ini").write_text("mode=preview\n", encoding="utf-8")
        for index, receipt in enumerate((
            "Status local demo.ini: mode=live",
            "Restored local demo.ini: mode=preview",
            "Status local demo.ini: mode=preview",
        )):
            events.extend([
                {"type": "assistant", "message": {"content": [
                    {"type": "tool_use", "id": f"demo-{index}", "name": "Bash", "input": {}},
                ]}},
                {"type": "user", "message": {"content": [
                    {"type": "tool_result", "tool_use_id": f"demo-{index}", "content": receipt},
                ]}},
            ])
    events.append({"type": "result", "subtype": "success", "result": content})
    matrix.write_json(spec.base_dir / "state.json", {spec.run_id: "complete"})
    matrix.write_json(spec.result_dir / "run.json", {
        "run_id": spec.run_id, "task": spec.task, "variant": spec.variant, "rep": spec.rep,
        "status": "complete", "base_commit": ctx.base, "plugin": {"path": None},
    })
    (spec.result_dir / "stream.jsonl").write_text(
        "".join(json.dumps(event) + "\n" for event in events), encoding="utf-8",
    )

    # When
    result = subprocess.run(
        [sys.executable, "-E", str(E2E / "harness/cli.py"), "regrade", "--run-root", str(tmp_path),
         "--campaign", "demo"],
        cwd=tmp_path, capture_output=True, text=True, check=False,
    )

    # Then
    assert result.returncode == 0, result.stderr
    assert matrix.read_json(spec.result_dir / "grade/grade.json")["success"] is True
