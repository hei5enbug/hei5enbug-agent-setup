#!/usr/bin/env python3
"""Run the approved GPT role follow-up comparisons sequentially."""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import gr_cases
import gr_core
import gr_drafting
import gr_judge
import gr_run
import gr_validation
import p8_run
from harness.measure_lock import hold

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "evals/.p8-runs"
REF = p8_run.REF
MODELS = ("gpt-6-astra", "gpt-6.2-astra", "gpt-6.1-terra", "gpt-6.2-sol")
HARD_CASES = ("M05hh", "M06h", "M07hh", "M08hh")
LAST_CALIBRATION = ("M05hh", "M07hh", "M08hh")
CHALLENGER_V3_CASES = ("p8-challenger-resume-v3", "p8-challenger-approval-v3", "p8-challenger-matcher-v3")


def metadata(out: Path, value: dict) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "comparison.json").write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def record(out: Path, issue: int, folder: str | None = None) -> None:
    if not any((out / "results").glob("*.json")):
        return
    command = [sys.executable, str(ROOT / "evals/e2e/harness/cli.py"), "record", "--role-results", str(out),
               "--issue", str(issue), "--revision", REF]
    if folder:
        command += ["--records-dir", str(ROOT / "evals/e2e/records" / folder)]
    subprocess.run(command, check=True)


def trial(out: Path, case: str, model: str, effort: str, rep: int, issue: int, folder: str | None = None) -> dict:
    role = gr_cases.CASES[case].role
    result = gr_core.result_path(out, role, case, model, effort, rep)
    if result.is_file():
        return json.loads(result.read_text())
    name = gr_core.run_name(role, case, model, effort, rep)
    if (out / "work" / name).exists():
        raise gr_run.CaseError(f"Recover the existing ungraded attempt before retrying {name}")
    p8_run.place(name)
    plugin = out / "plugin"
    if not (plugin / "scripts/role_runner.py").is_file():
        gr_core.plugin_copy(plugin, REF)
    gr_run.RUNNER_TIMEOUT = 600
    print(json.dumps({"starting": name}), flush=True)
    row = gr_run.execute(case, model, out, rep, plugin, effort)
    earlier = out / "earlier" / f"{name}.json"
    if earlier.is_file():
        attempts = json.loads(earlier.read_text())
        row.update(earlier_cost_usd=round(sum(item["cost_usd"] for item in attempts), 6),
                   earlier_wall_seconds=round(sum(item["wall_seconds"] for item in attempts), 3),
                   earlier_cost_complete=all(item.get("cost_complete", True) for item in attempts),
                   attempt_history=attempts)
        gr_core.write_result(out, row)
    print(json.dumps({key: row[key] for key in ("role", "case", "model", "effort", "rep", "passed", "failures", "cost_usd", "wall_seconds")}), flush=True)
    print(json.dumps({"rate_limits": p8_run.rate_limit(row)}), flush=True)
    record(out, issue, folder)
    return row


def korean() -> None:
    gr_drafting.install("ko")
    out = RAW / "122-ko"
    metadata(out, {
        "language": "ko", "scope": "Same D1, D2, and D3 cases, localized under the owner decision",
        "models": ["gpt-6.2-sol", "gpt-6-luna"], "effort": "high",
        "owner_blind_verdict": "pending", "similarity_threshold": 0.95,
        "prior_records": ["evals/e2e/records/p8-invalid-input/122.json", "evals/e2e/records/p8-english/122.json"],
        "selection_cost_scope": "Current Korean runs and their grading; discarded input/language phases are experiment overhead reported separately",
        "pins_changed": False,
    })
    for index, case in enumerate(("D1", "D2", "D3")):
        order = ("gpt-6.2-sol", "gpt-6-luna") if index % 2 == 0 else ("gpt-6-luna", "gpt-6.2-sol")
        for model in order:
            trial(out, case, model, "high", 1, 122, "p8-codex")


def calibration() -> None:
    out = RAW / "166-final-calibration"
    metadata(out, {"phase": "Second harder versions approved by the owner on 2026-12-10",
                   "cases": list(LAST_CALIBRATION), "selection_eligible": False,
                   "prior_calibration": "evals/e2e/records/p8-calibration/166.json",
                   "partial_completion_modality": "Design-document review, replacing the first harder code variant"})
    for case in LAST_CALIBRATION:
        trial(out, case, "gpt-6.1-terra", "high", 1, 166, "p8-final-calibration")


def fingerprint(case: str) -> str:
    value = {"assignment": dataclasses.asdict(gr_cases.CASES[case])}
    folder = None
    if case in CHALLENGER_V3_CASES:
        folder = gr_validation.source_definition(case)[0] / case
    elif case in gr_cases.REVIEW_COMPARISONS:
        folder = gr_cases.review_root(case) / case
    if folder is not None:
        value["files"] = {str(p.relative_to(folder)): p.read_text()
                          for p in sorted(folder.rglob("*")) if p.is_file() and "__pycache__" not in p.parts}
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def hard() -> None:
    for case in LAST_CALIBRATION:
        path = gr_core.result_path(RAW / "166-final-calibration", gr_cases.CASES[case].role, case, "gpt-6.1-terra", "high", 1)
        if not path.is_file():
            raise gr_run.CaseError("Finish the last calibration before freezing its cases")
    out = RAW / "166-final"
    hashes = {case: fingerprint(case) for case in HARD_CASES}
    saved = out / "comparison.json"
    prior = json.loads(saved.read_text()) if saved.is_file() else {}
    if prior.get("frozen_case_hashes") not in (None, hashes):
        raise gr_run.CaseError("Frozen hard-case inputs changed")
    specs = {
        "reviewer": {"cases": list(HARD_CASES[:3]), "models": list(MODELS), "discriminating_only": True,
                     "efforts": ["high", "xhigh", "max"]},
        "design": {"cases": ["M08hh"], "models": list(MODELS), "discriminating_only": True,
                   "efforts": ["high", "xhigh", "max"]},
        "worker": json.loads((RAW / "166/comparison.json").read_text())["role_specs"]["worker"],
    }
    meta = {**prior, "phase": "Final frozen cases after the owner-approved second harder calibration",
            "frozen_case_hashes": hashes, "role_specs": specs,
            "calibration_record": "evals/e2e/records/p8-final-calibration/166.json",
            "earlier_matrix": "evals/e2e/records/p8-initial/166.json",
            "reuse": "Four unchanged M06h trials and the twelve worker trials are reused from the initial matrix",
            "worker_policy_limit": "Upper worker efforts were measured on W4; this is an observed high-first policy, not a fixed-max full-matrix comparison",
            "discovery_provenance": "Existing public fixture provenance does not identify the model that first discovered the source defects; no advantage is inferred from that history"}
    metadata(out, meta)
    target = out / "results"
    target.mkdir(exist_ok=True)
    for source in (RAW / "166/results").glob("*.json"):
        row = json.loads(source.read_text())
        if row["case"] == "M06h" or row["role"] == "worker":
            dest = target / source.name
            if not dest.exists():
                dest.symlink_to(source.resolve())
    for index, case in enumerate(HARD_CASES):
        order = MODELS[index % len(MODELS):] + MODELS[:index % len(MODELS)]
        for model in order:
            trial(out, case, model, "high", 1, 166)
    retained = []
    for case in HARD_CASES:
        role = gr_cases.CASES[case].role
        outcomes = [json.loads(gr_core.result_path(out, role, case, model, "high", 1).read_text())["passed"] for model in MODELS]
        if any(outcomes) and not all(outcomes):
            retained.append(case)
    meta["retained_cases"] = retained
    meta["excluded_cases"] = {case: "Every candidate passed or every candidate failed at high" for case in HARD_CASES if case not in retained}
    for role in ("reviewer", "design"):
        specs[role]["repetitions"] = {case: 2 for case in retained if gr_cases.CASES[case].role == role}
    metadata(out, meta)
    for case in retained:
        role = gr_cases.CASES[case].role
        for model in MODELS:
            trial(out, case, model, "high", 2, 166)
            for effort in ("high", "xhigh", "max"):
                rows = [trial(out, case, model, effort, rep, 166) for rep in (1, 2)]
                if all(row["passed"] for row in rows):
                    break
    record(out, 166)


def challenger_v3() -> None:
    gr_validation.CHALLENGER_SOURCES.update({case: case for case in CHALLENGER_V3_CASES})
    gr_validation.install()
    out = RAW / "172-challenger-v3"
    meta = {"frozen_case_hashes": {case: fingerprint(case) for case in CHALLENGER_V3_CASES},
            "models": list(MODELS), "effort": "high", "repetitions": 2,
            "grader": {"model": gr_judge.MODEL, "effort": "high"}}
    saved = out / "comparison.json"
    if saved.is_file() and json.loads(saved.read_text()) != meta:
        raise gr_run.CaseError("Frozen challenger comparison inputs changed")
    metadata(out, meta)
    for rep in (1, 2):
        for index, case in enumerate(CHALLENGER_V3_CASES):
            offset = (index + rep - 1) % len(MODELS)
            for model in MODELS[offset:] + MODELS[:offset]:
                trial(out, case, model, "high", rep, 172, "p8-challenger-v3")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    stages = {"korean": korean, "calibration": calibration, "hard": hard, "challenger-v3": challenger_v3}
    parser.add_argument("stage", choices=stages)
    args = parser.parse_args()
    with hold(f"p8 approved followup {args.stage}"):
        try:
            stages[args.stage]()
        except gr_run.UsageLimit as error:
            print(json.dumps({"usage_limited": True, "error": str(error)}), flush=True)
            return 75
        except Exception as error:
            print(json.dumps({"ungraded": True, "error": str(error)}), flush=True)
            return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
