#!/usr/bin/env python3
"""Resume one bounded, sequential batch of the approved Codex measurements."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

import gr_cases
import gr_core
import gr_run
import gr_validation
from harness.measure_lock import hold

ROOT = Path(__file__).resolve().parents[2]
REF = "01dead858e30e01eeae5e54fd441934b031e6750"
MODELS = ("gpt-6-luna", "gpt-6.1-sol", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6-astra", "gpt-6.2-astra")
STAGES = {
    "challenger": (172, ("C1", "C2", "C3"), MODELS),
    "qa": (172, ("QA-M05h", "QA-M06h", "QA-M07h"), MODELS),
    "reviewer": (172, ("M05h", "M06h", "M07h"), MODELS),
    "worker": (166, ("M03h", "M04h", "W4"), ("gpt-6.1-terra", "gpt-6.2-sol")),
}


def units(stage: str, effort: str, rep: int) -> list[tuple[str, str]]:
    _, cases, models = STAGES[stage]
    if stage == "worker" and effort != "high":
        models = ("gpt-6.1-terra",)
    return [(case, model) for index, case in enumerate(cases)
            for model in models[(index + rep - 1) % len(models):] + models[:(index + rep - 1) % len(models)]]


def place(name: str) -> None:
    script = ROOT / "scripts" / "remote_compute.py"
    payload = {"work": [{"name": name, "kind": "agent", "cwd": str(ROOT), "repository": True, "extra_files": []}]}
    checked = subprocess.run([sys.executable, str(script), "check"], input=json.dumps(payload),
                             capture_output=True, text=True, check=True)
    offered = subprocess.run([sys.executable, str(script), "offer"], input=json.dumps({"check": json.loads(checked.stdout)}),
                             capture_output=True, text=True, check=True)
    result = json.loads(offered.stdout)
    if result.get("question") or result.get("blocked"):
        raise gr_run.CaseError(json.dumps(result))


def record(out: Path, issue: int) -> None:
    if any((out / "results").glob("*.json")):
        subprocess.run([sys.executable, str(ROOT / "evals/e2e/harness/cli.py"), "record", "--role-results", str(out),
                        "--issue", str(issue), "--revision", REF], check=True)


def rate_limit(row: dict) -> dict | None:
    entries = [event.get("payload", {}).get("rate_limits") for event in gr_core.read_events(Path(row["rollout"]))
               if event.get("type") == "event_msg" and event.get("payload", {}).get("type") == "token_count"]
    return entries[-1] if entries else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=STAGES)
    parser.add_argument("--effort", choices=gr_core.EFFORTS, default="high")
    parser.add_argument("--rep", type=int, default=1)
    parser.add_argument("--cases", help="comma-separated subset of this stage's fixed cases")
    parser.add_argument("--starts", type=int, default=6)
    parser.add_argument("--seconds", type=int, default=900)
    args = parser.parse_args()
    gr_validation.install()
    issue, _, _ = STAGES[args.stage]
    out = ROOT / "evals/.p8-runs" / str(issue)
    plugin = out / "plugin"
    if not (plugin / "scripts/role_runner.py").is_file():
        gr_core.plugin_copy(plugin, REF)
    began, started = time.monotonic(), 0
    with hold(f"p8 issue {issue} {args.stage} {args.effort} rep {args.rep}"):
        for case, model in units(args.stage, args.effort, args.rep):
            if args.cases and case not in args.cases.split(","):
                continue
            role = gr_cases.CASES[case].role
            path = gr_core.result_path(out, role, case, model, args.effort, args.rep)
            if path.is_file():
                continue
            if args.effort != "high" and not (args.stage == "worker" and case == "W4" and model == "gpt-6.1-terra" and args.effort == "max"):
                previous = "high" if args.effort == "xhigh" else "xhigh"
                prior = gr_core.result_path(out, role, case, model, previous, 1)
                if not prior.is_file() or json.loads(prior.read_text())["passed"]:
                    continue
            if started >= args.starts or time.monotonic() - began >= args.seconds - 720:
                print(json.dumps({"batch_finished": True, "starts": started}), flush=True)
                break
            name = gr_core.run_name(role, case, model, args.effort, args.rep)
            if (out / "work" / name).exists():
                print(json.dumps({"blocked": "an ungraded attempt must be recovered before a new attempt", "run": name}))
                return 3
            place(name)
            gr_run.RUNNER_TIMEOUT = 600
            started += 1
            print(json.dumps({"starting": name, "timeout": gr_run.RUNNER_TIMEOUT}), flush=True)
            try:
                row = gr_run.execute(case, model, out, args.rep, plugin, args.effort)
            except gr_run.UsageLimit as error:
                record(out, issue)
                print(json.dumps({"usage_limited": True, "unfinished": name, "error": str(error)}), flush=True)
                return 75
            except Exception as error:
                record(out, issue)
                print(json.dumps({"ungraded": name, "error": str(error)}), flush=True)
                return 3
            earlier = out / "earlier" / f"{name}.json"
            if earlier.is_file():
                attempts = json.loads(earlier.read_text())
                row["earlier_cost_usd"] = round(sum(item["cost_usd"] for item in attempts), 6)
                row["earlier_wall_seconds"] = round(sum(item["wall_seconds"] for item in attempts), 3)
                row["earlier_cost_complete"] = all(item.get("cost_complete", True) for item in attempts)
                row["attempt_history"] = attempts
                gr_core.write_result(out, row)
            print(json.dumps({key: row[key] for key in ("role", "case", "model", "effort", "rep", "passed", "failures", "cost_usd", "wall_seconds")}, ensure_ascii=False), flush=True)
            print(json.dumps({"rate_limits": rate_limit(row)}), flush=True)
            record(out, issue)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
