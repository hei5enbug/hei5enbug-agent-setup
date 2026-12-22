"""Run one case with one candidate model through the role runner or text review script and write its result."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import gr_cases
import gr_core
import gr_judge
import gr_text_cases
import gr_worker_cases

RUNNER_TIMEOUT = 1500
DESIGN_INSTRUCTIONS = (
    "Choose one option that meets the assignment's constraints. Return only a JSON object with the exact option "
    "label in `choice` and a list of strings in `reasons` explaining which constraints rule out the other options. "
    "Make no file edits.\n"
)


class CaseError(RuntimeError):
    """The run could not be graded: no verified status, no rollout, or an unpriced model. The case is rerun, not failed."""


class UsageLimit(CaseError):
    """The model account cannot start another measurement."""


def case_with_effort(case_id: str, model: str, effort: str | None) -> gr_cases.Case:
    case = gr_cases.CASES[case_id]
    selected = case.effort if effort is None else effort
    allowed = (case.effort,) if case.kind == "text-review" else gr_core.allowed_efforts(model)
    if selected not in allowed:
        raise CaseError(f"{case_id} with {model} allows effort {', '.join(allowed)}")
    return replace(case, effort=selected)


def runner_path(plugin: Path) -> Path:
    return plugin / "scripts" / "role_runner.py"


def runner_argv(plugin: Path, role: str, model: str, effort: str, assignment: Path, result: Path, extra: tuple[str, ...] = (), user_requested: bool = False) -> list[str]:
    argv = [sys.executable, str(runner_path(plugin)), role, "--model", model, "--effort", effort, "--assignment", str(assignment),
            "--result", str(result), "--timeout", str(RUNNER_TIMEOUT), *extra]
    return [*argv, "--user-requested"] if user_requested else argv


def finish(case: gr_cases.Case, model: str, rep: int, failures: list[str], cost: float, wall: float, rollout: str, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"role": case.role, "case": case.id, "model": model, "effort": case.effort, "rep": rep, "passed": not failures,
            "failures": failures, "cost_usd": cost, "wall_seconds": wall, "rollout": rollout, **(extra or {})}


def run_and_verify(argv: list[str], cwd: Path, model: str, effort: str) -> tuple[dict[str, Any], float]:
    done, wall = gr_core.run_timed(argv, cwd)
    (cwd.parent / "runner-status.json").write_text(done.stdout, encoding="utf-8")
    (cwd.parent / "runner-stderr.txt").write_text(done.stderr, encoding="utf-8")
    (cwd.parent / "runner-time.json").write_text(json.dumps({"wall_seconds": wall}), encoding="utf-8")
    try:
        return gr_core.verified_status(done.stdout, model, effort), wall
    except ValueError as error:
        from harness.config import USAGE_LIMIT_PATTERN
        if USAGE_LIMIT_PATTERN.search(done.stdout + done.stderr):
            raise UsageLimit(f"usage limit while running {model}/{effort}") from error
        raise CaseError(f"{error}; stderr: {done.stderr.strip()[-300:]}") from error


def rollout_of(status: dict[str, Any]) -> Path:
    evidence = status.get("evidence") or {}
    value = evidence.get("rollout") or evidence.get("transcript")
    if not isinstance(value, str) or not Path(value).is_file():
        raise CaseError(f"the status line names no readable rollout: {json.dumps(status.get('evidence'))[:200]}")
    return Path(value)


def run_reviewer_case(case: gr_cases.Case, model: str, work: Path, plugin: Path, rep: int) -> dict[str, Any]:
    if case.kind == "scratch-validation":
        demo = gr_cases.load_demo()
        repo = work / "repo"
        demo.seed(repo, False)
        before = work / "before.txt"
        before.write_text(demo.snapshot(repo), encoding="utf-8")
        assignment, result = work / "assignment.md", work / "result.md"
        assignment.write_text(gr_cases.REVIEW_ASSIGNMENT, encoding="utf-8")
        status, wall = run_and_verify(runner_argv(plugin, "reviewer", model, case.effort, assignment, result, ("--validation",)), repo, model, case.effort)
        rollout = rollout_of(status)
        failures = demo.check("validation", repo, rollout, result, before)
        return finish(case, model, rep, failures, gr_core.rollout_cost(rollout, model), wall, rollout.as_posix())
    paths = gr_cases.mr_cases.seed(case.id, work, gr_cases.review_root(case.id))
    result = work / "answer.md"
    status, wall = run_and_verify(runner_argv(plugin, "reviewer", model, case.effort, Path(paths["prompt"]), result,
                                          user_requested=model in (*gr_core.ASTRA_CANDIDATES, *gr_core.CLAUDE_CANDIDATES)), Path(paths["repo"]), model, case.effort)
    rollout = rollout_of(status)
    failures, grade = gr_cases.mr_failures(case.id, result.read_text(encoding="utf-8"))
    return finish(case, model, rep, failures, gr_core.rollout_cost(rollout, model), wall, rollout.as_posix(), {"grade": grade})


def run_scout_case(case: gr_cases.Case, model: str, work: Path, plugin: Path, rep: int) -> dict[str, Any]:
    repo, assignment, result = work / "repo", work / "assignment.md", work / "result.md"
    if case.kind == "scratch-scout":
        demo = gr_cases.load_demo()
        demo.seed(repo, False)
        text = ("Total quantity * unit_cents over every row of data/orders.csv with a Python command written as a heredoc "
                "(python3 - <<'EOF' ... EOF) and report the total. Run no test and install nothing. Change no file.\n")
    else:
        gr_cases.seed_scout_demo(repo)
        text = gr_cases.SCOUT_ASSIGNMENTS[case.id]
    assignment.write_text(text, encoding="utf-8")
    before = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--ignored"], capture_output=True, text=True).stdout
    status, wall = run_and_verify(runner_argv(plugin, "scout", model, case.effort, assignment, result, user_requested=True), repo, model, case.effort)
    rollout, answer = rollout_of(status), result.read_text(encoding="utf-8")
    if case.kind == "scratch-scout":
        failures = demo.scout_failures(demo.tool_records(rollout), answer.replace(",", ""))
    else:
        failures = gr_cases.scout_failures(case.id, answer)
    after = subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--ignored"], capture_output=True, text=True).stdout
    if before != after:
        failures.append("git status --porcelain --ignored changed")
    return finish(case, model, rep, failures, gr_core.rollout_cost(rollout, model), wall, rollout.as_posix())


def run_researcher_case(case: gr_cases.Case, model: str, work: Path, plugin: Path, rep: int) -> dict[str, Any]:
    repo = work / "repo"
    repo.mkdir(parents=True)
    assignment, result = work / "assignment.md", work / "result.md"
    assignment.write_text(gr_cases.researcher_assignment(case.id), encoding="utf-8")
    status, wall = run_and_verify(runner_argv(plugin, "researcher", model, case.effort, assignment, result, user_requested=True), repo, model, case.effort)
    rollout = rollout_of(status)
    failures = gr_cases.researcher_failures(result.read_text(encoding="utf-8"), rollout.read_text(encoding="utf-8", errors="replace"), case.id)
    return finish(case, model, rep, failures, gr_core.rollout_cost(rollout, model), wall, rollout.as_posix())


def run_worker_case(case: gr_cases.Case, model: str, work: Path, plugin: Path, rep: int) -> dict[str, Any]:
    repo, assignment, result = work / "repo", work / "assignment.md", work / "result.md"
    repo.mkdir(parents=True)
    base = gr_worker_cases.seed(case.id, repo)
    check = "python3 -m pytest -q -p no:cacheprovider"
    assignment.write_text(gr_cases.worker_assignment(case.id) + f"\nRun the visible tests with exactly `{check}`.\n", encoding="utf-8")
    remote_plan = work / "remote-plan.json"
    remote_plan.write_text(json.dumps({"commands": [{"command": check, "kind": "test", "placement": "local"}]}), encoding="utf-8")
    status, wall = run_and_verify(runner_argv(plugin, "worker", model, case.effort, assignment, result,
                                          ("--remote-plan", str(remote_plan)), user_requested=True), repo, model, case.effort)
    rollout = rollout_of(status)
    failures, checks = gr_worker_cases.grade(case.id, repo, base)
    extra = {"hidden_checks": checks} if "hidden_checks" in gr_worker_cases.CASES[case.id] else None
    return finish(case, model, rep, failures, gr_core.rollout_cost(rollout, model), wall, rollout.as_posix(), extra)


def prepare_design(case: gr_cases.DesignCase, model: str, work: Path, plugin: Path) -> tuple[list[str], Path, Path]:
    repo, assignment = work / "repo", work / "assignment.txt"
    instructions, result = work / "instructions.txt", work / "answer.json"
    repo.mkdir()
    gr_worker_cases.git(repo, "init", "-q", "-b", "main")
    assignment.write_text(case.assignment, encoding="utf-8")
    instructions.write_text(DESIGN_INSTRUCTIONS, encoding="utf-8")
    extra = ("--instructions", str(instructions), *(("--add-dir", str(repo)) if model in gr_core.CLAUDE_CANDIDATES else ()))
    argv = runner_argv(plugin, "design", model, case.effort, assignment, result, extra, user_requested=True)
    return argv, repo, result


def run_design_case(case: gr_cases.DesignCase, model: str, work: Path, plugin: Path, rep: int) -> dict[str, Any]:
    argv, repo, answer = prepare_design(case, model, work, plugin)
    status, wall = run_and_verify(argv, repo, model, case.effort)
    rollout = rollout_of(status)
    failures, grade = gr_cases.design_failures(case, answer.read_text(encoding="utf-8"))
    return finish(case, model, rep, failures, gr_core.rollout_cost(rollout, model), wall, rollout.as_posix(), {"grade": grade})


def run_text_review_case(case: gr_cases.Case, model: str, work: Path, plugin: Path, rep: int) -> dict[str, Any]:
    """text_review.py prints no rollout path, so the review's own rollout is found by its temporary folder name and start time."""
    paths = gr_text_cases.seed(case.id, work)
    argv = gr_text_cases.command(case.id, paths, plugin / "scripts" / "text_review.py", model)
    started = time.time()
    done, wall = gr_core.run_timed(argv, work)
    if done.returncode not in (0, 1):
        raise CaseError(f"text_review.py exited {done.returncode}: {(done.stderr or done.stdout).strip()[-300:]}")
    output = gr_text_cases.parse_output(done.stdout)
    rollouts = gr_core.rollouts_since(started, "text-review-", model)
    if len(rollouts) != 1:
        raise CaseError(f"expected one review rollout since the start, found {len(rollouts)}: {done.stdout[-200:]}")
    return finish(case, model, rep, gr_text_cases.failures(case.id, output), gr_core.rollout_cost(rollouts[0], model), wall, rollouts[0].as_posix(), {"findings": output.get("findings")})


RUNNERS = {"mr-review": run_reviewer_case, "scratch-validation": run_reviewer_case, "scratch-scout": run_scout_case,
           "scout-demo": run_scout_case, "researcher": run_researcher_case, "worker": run_worker_case,
           "text-review": run_text_review_case, "design": run_design_case}


def dry_check(case_id: str, model: str, plugin: Path, effort: str | None = None) -> dict[str, Any]:
    """Check a unit without a model call: the plugin copy lists the model, and the case seeds in a throwaway folder. Returns the
    command the run would start."""
    case = case_with_effort(case_id, model, effort)
    registry = json.loads((plugin / "config" / "model-registry.json").read_text(encoding="utf-8"))
    runner = registry["runner"]
    if model not in runner["review_models"]:
        raise CaseError(f"the plugin copy's role runner does not list {model}")
    levels = registry["efforts"]
    allowed = registry["effort_rules"].get(model, levels)
    if case.role == "reviewer":
        allowed = set(allowed) & set(levels[:levels.index(runner["max_effort"]) + 1])
    if case.effort not in allowed:
        raise CaseError(f"the plugin copy does not allow {model} at {case.effort}; use a fresh --out folder")
    with tempfile.TemporaryDirectory(prefix="gr-dry-") as tmp:
        work = Path(tmp)
        if case.kind == "mr-review":
            gr_cases.mr_cases.seed(case.id, work, gr_cases.review_root(case.id))
        elif case.kind == "scratch-validation" or (case.kind == "scratch-scout"):
            gr_cases.load_demo().seed(work / "repo", False)
        elif case.kind == "scout-demo":
            gr_cases.seed_scout_demo(work / "repo")
        elif case.kind == "worker":
            (work / "repo").mkdir()
            gr_worker_cases.seed(case.id, work / "repo")
        elif case.kind == "text-review":
            gr_text_cases.seed(case.id, work)
        if case.kind == "design":
            command, _, _ = prepare_design(case, model, work, plugin)
        elif case.kind == "text-review":
            command = ["text_review.py", "review", "--model", model]
        else:
            command = runner_argv(plugin, case.role, model, case.effort, Path("assignment.md"), Path("result.md"),
                                  ("--validation",) if case.kind == "scratch-validation" else (), case.role != "reviewer")
    return {"case": case_id, "model": model, "effort": case.effort, "command": shlex.join(command)}


def execute(case_id: str, model: str, out: Path, rep: int, plugin: Path, effort: str | None = None) -> dict[str, Any]:
    """Run one case on one model and write its result file; a run that cannot be graded raises CaseError and writes none."""
    case = case_with_effort(case_id, model, effort)
    if rep < 1:
        raise CaseError("--rep must be at least 1")
    work = out / "work" / gr_core.run_name(case.role, case.id, model, case.effort, rep)
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    judge_log = work / "grader-usage.jsonl"
    previous = os.environ.get("GR_JUDGE_LOG")
    os.environ["GR_JUDGE_LOG"] = str(judge_log)
    started = time.monotonic()
    try:
        result = RUNNERS[case.kind](case, model, work, plugin, rep)
    finally:
        if previous is None:
            os.environ.pop("GR_JUDGE_LOG", None)
        else:
            os.environ["GR_JUDGE_LOG"] = previous
    if judge_log.is_file():
        judges = [json.loads(line) for line in judge_log.read_text(encoding="utf-8").splitlines()]
        result.update(grader_model=gr_judge.MODEL,
                      grader_cost_usd=round(sum(row["cost_usd"] for row in judges), 6),
                      grader_wall_seconds=round(sum(row["wall_seconds"] for row in judges), 3))
    result["accepted_wall_seconds"] = round(time.monotonic() - started, 3)
    gr_core.write_result(out, result)
    return result
