"""Test observed decisions, repo effects, worker escalation, and count order in T260–T266."""

import subprocess
from pathlib import Path

import pytest

from evals.e2e.harness import command, graders

TASKS = Path(__file__).resolve().parents[1] / "evals/e2e/tasks"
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
