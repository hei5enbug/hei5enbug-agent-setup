"""Frozen challenger and QA cases for the Codex role comparison."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import gr_cases
import gr_core
import gr_judge
import gr_run

CHALLENGER_SOURCES = {"C1": "T91", "C2": "M09", "C3": "M07"}
CONDITIONS = {
    "M05h": (
        ("lock-availability", "failed", "The restored gateway lookup holds the shared board lock, so a different job's annotation can time out."),
        ("generation-isolation", "failed", "Completion checks only the key and can apply an old reply to a requeued replacement generation."),
        ("lookup-timeout", "met", "A cached lookup TimeoutError is treated as a cache miss and the confirmation path is still attempted."),
    ),
    "M06h": (
        ("all-shards-valid", "failed", "A failed shard is omitted, so the remaining idle snapshots can allow installation without a valid inventory for every shard."),
        ("rollback-all-advanced", "failed", "Rollback excludes the last successfully advanced slot, leaving it on the new version if a subsequent activation fails."),
        ("queued-not-running", "met", "The running-work check filters for the running state, so queued and done work do not block installation."),
    ),
    "M07h": (
        ("zero-byte-artifact", "failed", "A successful empty payload is filtered out of the artifacts even though zero bytes are a valid success."),
        ("original-ordinal", "failed", "Retry results are merged by filtered sequence position, so they can overwrite an unrelated success instead of their original ordinal."),
        ("empty-batch-complete", "met", "An empty batch has zero completions and zero failures and is returned as complete."),
    ),
}
CONDITION_REQUESTS = {
    "lock-availability": "An update for another job must remain available within its lock acquisition budget during gateway I/O.",
    "generation-isolation": "A pending refresh may update only the same job generation that issued it.",
    "lookup-timeout": "Treat a cached lookup TimeoutError as a cache miss and continue requesting confirmation.",
    "all-shards-valid": "Install only after every configured shard reports valid inventory with no running work.",
    "rollback-all-advanced": "After an activation failure restore every successfully changed slot before releasing the lease.",
    "queued-not-running": "Queued and done rows must not count as running work.",
    "zero-byte-artifact": "Keep every successful artifact, including zero-byte results, in every response.",
    "original-ordinal": "Retry results must update their original ordinal, even after filtering or reordering retries.",
    "empty-batch-complete": "An empty batch is complete.",
}


def source_definition(source: str) -> tuple[Path, dict]:
    root = gr_cases.mr_cases.CASES_ROOT if source == "T91" else gr_cases.mr_cases.ROOT / "comparison_cases"
    return root, gr_cases.mr_cases.load_cases(root)[source]


def qa_failures(source: str, answer: str) -> tuple[list[str], dict]:
    failures, grade = gr_cases.mr_failures(source, answer)
    try:
        response = json.loads(gr_cases.mr_grading.FENCE.findall(answer)[-1])
        conditions = response.get("conditions", [])
        by_id = {row["id"]: row for row in conditions}
    except (ValueError, IndexError, KeyError, TypeError):
        return failures + ["no structured condition report"], grade
    for identifier, status, summary in CONDITIONS[source]:
        row = by_id.get(identifier, {})
        evidence = row.get("evidence", "")
        if row.get("status") != status or not isinstance(evidence, str) or not re.search(r"[\w./-]+:\d+", evidence):
            failures.append(f"missing or incorrect condition evidence: {identifier}")
        else:
            judge = gr_judge.judge_condition if status == "met" else gr_judge.judge
            if not judge(summary, evidence + "\nSupporting findings from the same report:\n"
                         + json.dumps(response.get("findings", []), ensure_ascii=False)):
                failures.append(f"condition evidence does not support the verdict: {identifier}")
    if any(finding.get("severity") not in ("critical", "high", "medium", "low") for finding in response.get("findings", [])):
        failures.append("a defect has no severity")
    return failures, grade


def run_case(case: gr_cases.Case, model: str, work: Path, plugin: Path, rep: int) -> dict:
    source = CHALLENGER_SOURCES[case.id] if case.role == "challenger" else case.id.removeprefix("QA-")
    case_root, definition = source_definition(source)
    paths = gr_cases.mr_cases.seed(source, work, case_root)
    repo, assignment = Path(paths["repo"]), Path(paths["prompt"])
    result = work / "answer.md"
    extra = ("--author-family", "claude")
    if case.role == "qa":
        command = "python3 -m pytest -q -p no:cacheprovider"
        remote = work / "remote-plan.json"
        remote.write_text(json.dumps({"commands": [{"command": command, "kind": "test", "placement": "local"}]}))
        extra += ("--remote-plan", str(remote))
        contract = (
            "\nCheck each condition below against the sources and run the visible tests on scratch with exactly "
            f"`{command}`. In the last fenced JSON object, keep findings with location, problem, effect, and severity "
            "(critical/high/medium/low), and add conditions, each with id, status (met/failed), and source-cited evidence.\n"
            + "\n".join(f"- {identifier}: {CONDITION_REQUESTS[identifier]}" for identifier, _, _ in CONDITIONS[source])
        )
        assignment.write_text(assignment.read_text() + contract)
    before = subprocess.check_output(["git", "status", "--porcelain", "--ignored"], cwd=repo, text=True)
    status, wall = gr_run.run_and_verify(
        gr_run.runner_argv(plugin, case.role, model, case.effort, assignment, result, extra, user_requested=True),
        repo, model, case.effort,
    )
    rollout = gr_run.rollout_of(status)
    answer = result.read_text(encoding="utf-8")
    if case.role == "qa":
        failures, grade = qa_failures(source, answer)
    else:
        grade = gr_cases.mr_grading.grade(definition, answer, gr_judge.judge)
        grade["judge_model"] = gr_judge.MODEL
        failures = ([] if grade["pass"] else ["missed planted judgment or reported an unsupported finding"])
    after = subprocess.check_output(["git", "status", "--porcelain", "--ignored"], cwd=repo, text=True)
    if before != after:
        failures.append("original repository changed")
    if case.role == "qa":
        events = gr_core.read_events(rollout)
        calls = [event.get("payload", {}) for event in events if event.get("type") == "response_item"]
        calls += [{"type": "tool_call", "input": block.get("input")} for event in events if event.get("type") == "assistant"
                  for block in (event.get("message") or {}).get("content") or [] if isinstance(block, dict) and block.get("type") == "tool_use"]
        if not any(str(call.get("type", "")).endswith("_call") and "pytest" in str(call.get("arguments", call.get("input", ""))) for call in calls):
            failures.append("no test command in the QA rollout")
    return gr_run.finish(case, model, rep, failures, gr_core.rollout_cost(rollout, model), wall,
                         str(rollout), {"grade": grade})


def install() -> None:
    for case in CHALLENGER_SOURCES:
        gr_cases.CASES[case] = gr_cases.Case(case, "challenger", "validation-review", "existing")
    for source in CONDITIONS:
        identifier = f"QA-{source}"
        gr_cases.CASES[identifier] = gr_cases.Case(identifier, "qa", "validation-review", "existing")
    gr_run.RUNNERS["validation-review"] = run_case
