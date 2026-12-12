#!/usr/bin/env python3
"""Seed, grade, and record Claude reviewer comparisons."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import mr_cases  # noqa: E402
import mr_evidence  # noqa: E402
import mr_grading  # noqa: E402
import mr_pins  # noqa: E402
import mr_record  # noqa: E402

REPO_ROOT = HERE.parents[1]
RECORD_PATH = HERE / "record.json"
ISSUE = 84
SKILL_REVIEW_CANDIDATES = (("claude-opus-5-5", "high"), ("claude-sonnet-5-5", "high"))
SKILL_REVIEW_AGENT = "hei5enbug-agent-setup:reviewer"


def parse_candidate(value: str) -> tuple[str, str]:
    model, _, effort = value.partition("/")
    if (model, effort) not in (*mr_record.CANDIDATES, *SKILL_REVIEW_CANDIDATES):
        raise argparse.ArgumentTypeError(f"unknown candidate {value!r}; expected a listed model/effort pair")
    return model, effort


def recorded_roles() -> dict[str, str]:
    """Return the role of every case the stored record holds: the live cases and the retired ones."""
    return {**mr_cases.roles_by_case(mr_cases.load_cases()), **mr_record.RETIRED_CASES}


def gradable_cases() -> dict[str, dict[str, Any]]:
    skill_review = mr_cases.SKILL_REVIEW_CASES_ROOT
    return {
        **mr_cases.load_cases(),
        **mr_cases.load_cases(skill_review),
        **mr_cases.load_cases(skill_review.with_name("p126h")),
    }


def run_source(args: argparse.Namespace, expected_agent: str | None = None) -> dict[str, str]:
    return mr_evidence.status_session(Path(args.status_line).read_text(encoding="utf-8"), expected_agent)


def result_entry(
    case_id: str, candidate: tuple[str, str], grade: dict[str, Any], evidence: dict[str, Any],
    attempts: int, earlier_cost: float, earlier_wall: float,
) -> dict[str, Any]:
    model, effort = candidate
    return {
        "case": case_id, "model": model, "effort": effort, "passed": bool(grade["pass"]),
        "host_model": evidence["host_model"], "host_effort": evidence["host_effort"],
        "cost_usd": round(evidence["cost_usd"] + earlier_cost, 6),
        "wall_seconds": round(evidence["wall_seconds"] + earlier_wall, 3), "attempts": attempts,
    }


def command_seed(args: argparse.Namespace) -> int:
    print(json.dumps(mr_cases.seed(args.case, Path(args.out))))
    return 0


def command_grade(args: argparse.Namespace) -> int:
    grade = mr_grading.grade(gradable_cases()[args.case], Path(args.answer).read_text(encoding="utf-8"))
    print(json.dumps(grade))
    return 0 if grade["pass"] else 1


def command_evidence(args: argparse.Namespace) -> int:
    print(json.dumps(mr_evidence.run_evidence(run_source(args)["session"])))
    return 0


def command_result(args: argparse.Namespace) -> int:
    case = gradable_cases()[args.case]
    packet = case["kind"] in mr_grading.PACKET_CHECKS
    candidates = SKILL_REVIEW_CANDIDATES if packet else mr_record.CANDIDATES
    model, effort = args.candidate
    if args.candidate not in candidates:
        raise mr_evidence.EvidenceError(f"{model}/{effort} is not a candidate for {args.case}")
    source = run_source(args, SKILL_REVIEW_AGENT if packet else None)
    if (source["model"], source["effort"]) != (model, effort):
        raise mr_evidence.EvidenceError(f"the run record shows {source['model']}/{source['effort']}, not {model}/{effort}")
    evidence = mr_evidence.run_evidence(source["session"])
    if packet and (evidence["host_model"], evidence["host_effort"]) != (model, effort):
        raise mr_evidence.EvidenceError(
            f"the host transcript shows {evidence['host_model']}/{evidence['host_effort']}, expected {model}/{effort}"
        )
    grade = mr_grading.grade(case, Path(args.answer).read_text(encoding="utf-8"))
    entry = result_entry(
        args.case, args.candidate, grade, evidence, args.attempts, args.earlier_cost, args.earlier_wall,
    )
    Path(args.out).write_text(json.dumps(entry, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"entry": entry, "grade": grade}))
    return 0


def command_build(args: argparse.Namespace) -> int:
    roles = recorded_roles()
    results = [json.loads(Path(path).read_text(encoding="utf-8")) for path in args.results]
    record = mr_record.build_record(ISSUE, roles, results)
    path = Path(args.out)
    if path.resolve() == RECORD_PATH.resolve() and path.exists():
        previous = json.loads(path.read_text(encoding="utf-8"))
        if "owner_override" in previous:
            record["owner_override"] = previous["owner_override"]
    problems = mr_record.record_problems(record, roles)
    for problem in problems:
        print(f"problem: {problem}")
    if not problems:
        path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return 1 if problems else 0


def command_check(args: argparse.Namespace) -> int:
    roles = recorded_roles()
    record = json.loads(RECORD_PATH.read_text(encoding="utf-8"))
    registry = json.loads((REPO_ROOT / "config" / "model-registry.json").read_text(encoding="utf-8"))
    problems = mr_record.record_problems(record, roles)
    if not problems:
        problems = mr_pins.pin_problems(record, registry, lambda name: (REPO_ROOT / name).read_text(encoding="utf-8"))
    for problem in problems:
        print(f"problem: {problem}")
    print(f"status: {record['status']}")
    for role, decision in mr_record.decisions(record).items():
        print(f"{role}: {decision['status']} {decision['winner'] or ''}")
    override = record.get("owner_override")
    if not problems and override:
        print(f"owner override {override['date']}")
        for author in ("gpt", "claude"):
            review = override[author]
            print(f"{author}-authored: {review['model']}/{review['effort']}")
    return 1 if problems else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    seed = commands.add_parser("seed", help="create <out>/repo and <out>/prompt.md for a case")
    seed.add_argument("case", choices=sorted(mr_cases.load_cases()))
    seed.add_argument("--out", required=True)
    grade = commands.add_parser("grade", help="grade an answer file; exit 1 when the case fails")
    grade.add_argument("case", choices=sorted(gradable_cases()))
    grade.add_argument("--answer", required=True)
    for name, helptext in (("evidence", "print a run's host-verified model, effort, cost, and wall time"),
                           ("result", "grade an answer and write its record entry")):
        sub = commands.add_parser(name, help=helptext)
        sub.add_argument("--status-line", required=True, help="file holding the role runner status line")
        if name == "result":
            sub.add_argument("case", choices=sorted(gradable_cases()))
            sub.add_argument("--candidate", required=True, type=parse_candidate, help="model/effort")
            sub.add_argument("--answer", required=True)
            sub.add_argument("--out", required=True)
            sub.add_argument("--attempts", type=int, default=1)
            sub.add_argument("--earlier-cost", type=float, default=0.0, help="cost of earlier attempts")
            sub.add_argument("--earlier-wall", type=float, default=0.0, help="wall seconds of earlier attempts")
    build = commands.add_parser("build", help="write record.json from the 20 result files")
    build.add_argument("--results", nargs="+", required=True)
    build.add_argument("--out", default=str(RECORD_PATH))
    commands.add_parser("check", help="validate record.json and the repository's pins against it")
    return parser


COMMANDS = {
    "seed": command_seed, "grade": command_grade, "evidence": command_evidence, "result": command_result,
    "build": command_build, "check": command_check,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return COMMANDS[args.command](args)
    except (mr_evidence.EvidenceError, OSError, ValueError, KeyError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
