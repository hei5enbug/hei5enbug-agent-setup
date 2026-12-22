#!/usr/bin/env python3
"""Run the fielded worker cases on Claude models through the current role runner, for the same comparison as the GPT
candidates of sol_migration_run.py; the Opus row also stands for the main session doing the task itself.

usage: claude_worker_run.py --out <dir> [--models m1,m2] [--cases W1,...] [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gr_core
import gr_worker_cases
import sol_migration_run
from harness import pricing  # noqa: F401
from harness.measure_lock import hold

ROOT = Path(__file__).resolve().parents[2]
MODELS = ("claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5")
RUNNABLE = (*MODELS, "claude-sonnet-5-6", "claude-opus-5-6")
CHECK = "python3 -m pytest -q -p no:cacheprovider"


def claude_cost(status: dict) -> float:
    """List cost of the worker transcript: one usage per API message id, priced by the message's model."""
    transcript = (status.get("evidence") or {}).get("transcript")
    if not transcript:
        return float("nan")
    usages: dict[str, tuple[str, dict]] = {}
    for line in Path(transcript).read_text(encoding="utf-8").splitlines():
        event = json.loads(line)
        message = event.get("message") or {}
        if event.get("type") == "assistant" and message.get("usage") and message.get("model"):
            usages[message.get("id") or event.get("uuid")] = (message["model"], message["usage"])
    total = 0.0
    for model, usage in usages.values():
        cache = usage.get("cache_creation") or {}
        one_hour = int(cache.get("ephemeral_1h_input_tokens", 0))
        cost = pricing.claude_cost(model, {
            "input": usage.get("input_tokens", 0), "output": usage.get("output_tokens", 0),
            "cache_read": usage.get("cache_read_input_tokens", 0), "cache_write_1h": one_hour,
            "cache_write_5m": cache.get("ephemeral_5m_input_tokens",
                                        max(int(usage.get("cache_creation_input_tokens", 0)) - one_hour, 0))})
        if cost is None:
            raise ValueError(f"no listed price for {model}")
        total += cost
    return round(total, 6)


def run(case: str, model: str, rep: int, out: Path, effort: str = "high") -> dict:
    name = f"worker__{case}__{model}__{effort}__r{rep}"
    work = out / "work" / name
    result_path = out / "results" / f"{name}.json"
    if result_path.is_file():
        return json.loads(result_path.read_text())
    work.mkdir(parents=True, exist_ok=True)
    repo = work / "repo"
    repo.mkdir(exist_ok=True)
    base = gr_worker_cases.seed(case, repo)
    assignment = work / "assignment.md"
    assignment.write_text(sol_migration_run.fielded_assignment(model, effort)(case)
                          + f"\nRun the visible tests with exactly `{CHECK}`.\n", encoding="utf-8")
    plan = work / "remote-plan.json"
    plan.write_text(json.dumps({"placement": "local",
                                "commands": [{"command": CHECK, "kind": "test", "placement": "local"}]}))
    argv = [sys.executable, str(ROOT / "scripts/role_runner.py"), "implementation", "--host", "claude",
            "--user-requested", "--model", model, "--effort", effort, "--instructions", str(ROOT / "agents/worker.md"),
            "--assignment", str(assignment), "--result", str(work / "result.md"), "--add-dir", str(repo),
            "--remote-plan", str(plan)]
    done, wall = gr_core.run_timed(argv, repo)
    (work / "runner-status.json").write_text(done.stdout, encoding="utf-8")
    (work / "runner-stderr.txt").write_text(done.stderr, encoding="utf-8")
    status = json.loads(done.stdout.strip().splitlines()[-1]) if done.stdout.strip() else {}
    failures, _ = gr_worker_cases.grade(case, repo, base)
    row = {"role": "worker", "case": case, "model": model, "effort": effort, "rep": rep,
           "passed": not failures and status.get("exit") == 0 and status.get("verified") is True,
           "failures": failures, "runner_exit": status.get("exit"), "verified": status.get("verified"),
           "host_model": status.get("model"), "host_effort": status.get("effort"),
           "cost_usd": claude_cost(status), "wall_seconds": round(wall, 3), "evidence": status.get("evidence")}
    result_path.parent.mkdir(parents=True, exist_ok=True)
    result_path.write_text(json.dumps(row, indent=1))
    return row


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--models", default=",".join(MODELS))
    parser.add_argument("--cases", default=",".join(sol_migration_run.WORKER_CASES))
    parser.add_argument("--effort", default="high", choices=("medium", "high", "xhigh"))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--parallel", type=int, default=1)
    args = parser.parse_args()
    units = [(case, model, 1) for case in args.cases.split(",") for model in args.models.split(",")]
    units += [("W4", model, 2) for model in args.models.split(",") if "W4" in args.cases.split(",")]
    if args.dry_run:
        for unit in units:
            print(json.dumps({"would_run": unit}))
        return 0

    def one(unit: tuple[str, str, int]) -> None:
        case, model, rep = unit
        print(json.dumps({"starting": unit, "at": time.strftime("%H:%M:%S")}), flush=True)
        row = run(case, model, rep, args.out, args.effort)
        print(json.dumps({k: row[k] for k in ("case", "model", "rep", "passed", "failures", "runner_exit",
                                               "host_model", "cost_usd", "wall_seconds")}, ensure_ascii=False),
              flush=True)

    with hold("claude worker comparison"), ThreadPoolExecutor(max_workers=args.parallel) as pool:
        list(pool.map(one, units))
    return 0


if __name__ == "__main__":
    sys.exit(main())
