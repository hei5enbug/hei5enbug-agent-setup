#!/usr/bin/env python3
"""Measure the allowed candidates that replace gpt-6.2-sol in its roles, on the cases that decided those roles.

The earlier p8 measurement ran every other candidate on the same cases at the same plugin revision; this campaign
adds only the candidates it lacks, so its results compare with the recorded ones.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import gr_cases
import gr_core
import gr_run
import gr_validation
from harness.measure_lock import hold
from p8_run import REF, place, rate_limit

ROOT = Path(__file__).resolve().parents[2]
ISSUE = "sol-migration"
WORKER_CASES = ("W1", "W2", "W3", "W4", "W5", "W6", "M03h", "M04h")
UNITS = {
    "qa": [(case, "gpt-6.1-sol", "high", 2) for case in ("QA-M05h", "QA-M06h", "QA-M07h")],
    "worker": [(case, model, effort, 1) for case in WORKER_CASES
               for model, effort in (("gpt-6.1-sol", "xhigh"), ("gpt-6.3-astra", "high"))]
    + [("W4", model, effort, 2) for model, effort in (("gpt-6.1-sol", "xhigh"), ("gpt-6.3-astra", "high"))],
    "design": [(case, model, effort, 1) for case in ("M08h", "M08hh")
               for model, effort in (("gpt-6.1-sol", "xhigh"), ("gpt-6.3-astra", "high"))],
}
# The worker definition stops without an edit when a required assignment field is missing, as a coordinator's real
# assignment never omits one. The fielded stage gives every candidate, the current pin included, the same complete
# assignment, so its results compare with each other and not with the earlier stage.
FIELDED_CANDIDATES = (("gpt-6.2-sol", "high"), ("gpt-6.1-sol", "high"), ("gpt-6.1-sol", "xhigh"),
                      ("gpt-6.3-astra", "high"), ("gpt-6.1-terra", "xhigh"))
UNITS["worker-fielded"] = ([(case, model, effort, 1) for case in WORKER_CASES for model, effort in FIELDED_CANDIDATES]
                           + [("W4", model, effort, 2) for model, effort in FIELDED_CANDIDATES])
PLAIN_ASSIGNMENT = gr_cases.worker_assignment


def fielded_assignment(model: str, effort: str):
    def assignment(case_id: str) -> str:
        return (f"You are an assigned worker. Other workers may be editing the workspace; preserve their changes.\n\n"
                f"- Task ID: {case_id}\n"
                f"- Concrete result and allowed edit paths: {PLAIN_ASSIGNMENT(case_id).strip()}\n"
                "- Protected paths: every path the result above does not allow.\n"
                "- Prerequisites and shared-resource exclusions: none.\n"
                "- Persistent additions: none. SQL additions: none.\n"
                "- Decisions: none.\n"
                "- Verification and completion evidence: the visible test command below passes; report the changed "
                "paths and the test result.\n"
                f"- Selected model and effort: {model}, {effort}.\n")
    return assignment


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=UNITS)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    gr_validation.install()
    plugin = args.out / "plugin"
    if not args.dry_run and not (plugin / "scripts/role_runner.py").is_file():
        gr_core.plugin_copy(plugin, REF)
    with hold(f"{ISSUE} {args.stage}"):
        for case, model, effort, rep in UNITS[args.stage]:
            role = gr_cases.CASES[case].role
            if gr_core.result_path(args.out, role, case, model, effort, rep).is_file():
                continue
            name = gr_core.run_name(role, case, model, effort, rep)
            if args.dry_run:
                print(json.dumps({"would_run": name}), flush=True)
                continue
            place(name)
            if args.stage == "worker-fielded":
                gr_cases.worker_assignment = fielded_assignment(model, effort)
            gr_run.RUNNER_TIMEOUT = 900
            print(json.dumps({"starting": name, "at": time.strftime("%H:%M:%S")}), flush=True)
            try:
                row = gr_run.execute(case, model, args.out, rep, plugin, effort)
            except gr_run.UsageLimit as error:
                print(json.dumps({"usage_limited": name, "error": str(error)}), flush=True)
                return 75
            except Exception as error:  # an ungraded run stops the batch so its cause is read before any retry
                print(json.dumps({"ungraded": name, "error": str(error)}), flush=True)
                return 3
            keys = ("role", "case", "model", "effort", "rep", "passed", "failures", "cost_usd", "wall_seconds")
            print(json.dumps({key: row.get(key) for key in keys}, ensure_ascii=False), flush=True)
            print(json.dumps({"rate_limits": rate_limit(row)}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
