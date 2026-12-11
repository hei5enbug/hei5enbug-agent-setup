#!/usr/bin/env python3
"""GPT role comparison: run one case with one candidate, build the language results, and decide from the result files.

  python3 evals/gpt-roles/gr_cli.py plan
  python3 evals/gpt-roles/gr_cli.py run <case> <model> --out <folder> [--effort high|xhigh|max] [--rep 1]
  python3 evals/gpt-roles/gr_cli.py records --out <folder> [--deciding-case <case>]
  python3 evals/gpt-roles/gr_cli.py regrade --out <folder> [--dry-run]
  python3 evals/gpt-roles/gr_cli.py language-results --out <folder>
  python3 evals/gpt-roles/gr_cli.py decide --out <folder>
  python3 evals/gpt-roles/gr_cli.py ties --out <folder> --role <role>

`run` writes <folder>/results/<role>__<case>__<model>__<effort>__r<rep>.json and exits 0 whenever it wrote one, whether
the case passed or not. It exits 3 when the run could not be graded. Regrading calls only the semantic judge."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gr_cases  # noqa: E402
import gr_core  # noqa: E402
import gr_decide  # noqa: E402
import gr_judge  # noqa: E402
import gr_language  # noqa: E402
import gr_run  # noqa: E402

EXIT_UNGRADED = 3
ROLE_CANDIDATES = {
    "reviewer": gr_core.SOL_CANDIDATES + gr_core.ASTRA_CANDIDATES,
    "design": (*gr_core.ASTRA_CANDIDATES, "gpt-6.1-terra", "gpt-6.2-sol"), "text_review": gr_core.SOL_CANDIDATES,
    "language": gr_core.SOL_CANDIDATES, "worker": gr_core.WORKER_CANDIDATES, "scout": gr_core.LUNA_CANDIDATES,
    "researcher": gr_core.LUNA_CANDIDATES,
}
COMPARISON_WORKERS = ("gpt-6.1-terra", "gpt-6.2-sol")
COMPARISON_CANDIDATES = {
    **dict.fromkeys(("M03", "M03h", "M04", "M04h", "M10", "M10h"), COMPARISON_WORKERS),
    **dict.fromkeys((*gr_cases.REVIEW_COMPARISONS, "M08", "M08h"), ROLE_CANDIDATES["design"]),
}


def command_plan(args: argparse.Namespace) -> int:
    rows = []
    for role, cases in gr_cases.ROLE_CASES.items():
        for case_id in cases:
            case = gr_cases.CASES[case_id]
            models = COMPARISON_CANDIDATES.get(case_id, ROLE_CANDIDATES[role])
            rows.append({"role": role, "case": case_id, "source": case.source, "effort": case.effort, "models": list(models)})
    rows.append({"role": "language", "case": "t1,t3,t5", "source": "existing", "effort": gr_language.EFFORT, "models": list(ROLE_CANDIDATES["language"])})
    print(json.dumps(rows, indent=1))
    return 0


def command_run(args: argparse.Namespace) -> int:
    out = Path(args.out).resolve()
    plugin = out / "plugin"
    try:
        if not (plugin / "scripts" / "role_runner.py").is_file():
            gr_core.plugin_copy(plugin, args.ref)
        if args.dry_run:
            result = gr_run.dry_check(args.case, args.model, plugin, args.effort)
        else:
            result = gr_run.execute(args.case, args.model, out, args.rep, plugin, args.effort)
    except (gr_run.CaseError, gr_judge.JudgeError) as error:
        print(json.dumps({"case": args.case, "model": args.model,
                          "effort": args.effort or gr_cases.CASES[args.case].effort, "error": str(error)}))
        return 75 if isinstance(error, gr_run.UsageLimit) else EXIT_UNGRADED
    print(json.dumps(result, ensure_ascii=False))
    return 0


def command_language_results(args: argparse.Namespace) -> int:
    out = Path(args.out).resolve()
    found = gr_language.results(out / "kw")
    for result in found:
        gr_core.write_result(out, result)
    print(json.dumps({"written": len(found)}))
    return 0


def command_decide(args: argparse.Namespace) -> int:
    print(json.dumps(gr_decide.registry_plan(gr_core.load_results(Path(args.out).resolve())), indent=1))
    return 0


def command_records(args: argparse.Namespace) -> int:
    results = gr_core.load_results(Path(args.out).resolve())
    try:
        rows = gr_decide.record_results(results, set(args.deciding_case))
    except ValueError as error:
        print(json.dumps({"error": str(error)}))
        return EXIT_UNGRADED
    print(json.dumps(rows, indent=1))
    return 0


def command_regrade(args: argparse.Namespace) -> int:
    out = Path(args.out).resolve()
    report = []
    for saved in gr_core.load_results(out):
        case = gr_cases.CASES.get(saved["case"])
        if case is None or (case.id not in gr_cases.REVIEW_COMPARISONS and not isinstance(case, gr_cases.DesignCase)):
            continue
        run = gr_core.run_name(saved["role"], case.id, saved["model"], saved["effort"], saved["rep"])
        row = {"run": run, "old_passed": saved["passed"]}
        report.append(row)
        design = isinstance(case, gr_cases.DesignCase)
        answer_file = out / "work" / run / ("answer.json" if design else "answer.md")
        judge = (lambda summary, finding: None) if args.dry_run else gr_judge.judge
        try:
            answer = answer_file.read_text(encoding="utf-8")
            if design:
                failures, grade = gr_cases.design_failures(case, answer, judge)
            else:
                failures, grade = gr_cases.mr_failures(case.id, answer, judge)
            if args.dry_run and grade["verdicts"]:
                row.update(new_passed=None, judge_model=grade["judge_model"], verdicts=grade["verdicts"])
                continue
            row.update(new_passed=not failures, failures=failures, grade=grade)
            if not args.dry_run:
                previous = {key: saved[key] for key in ("passed", "failures", "grade") if key in saved}
                gr_core.write_result(out, {
                    **saved, "passed": not failures, "failures": failures, "grade": grade,
                    "previous_verdict": saved.get("previous_verdict", previous),
                })
        except (OSError, ValueError, gr_judge.JudgeError) as error:
            row["error"] = str(error) if isinstance(error, gr_judge.JudgeError) else type(error).__name__
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return EXIT_UNGRADED if any("error" in row for row in report) else 0


def command_ties(args: argparse.Namespace) -> int:
    group = gr_decide.tie_models(gr_core.load_results(Path(args.out).resolve()), args.role, ROLE_CANDIDATES[args.role])
    print(json.dumps(group))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("plan").set_defaults(handler=command_plan)
    run = commands.add_parser("run")
    run.add_argument("case", choices=sorted(gr_cases.CASES))
    run.add_argument("model", choices=gr_core.ALL_CANDIDATES)
    run.add_argument("--out", required=True)
    run.add_argument("--effort", choices=gr_core.EFFORTS, help="override the case's effort")
    run.add_argument("--rep", type=int, default=1)
    run.add_argument("--ref", default="HEAD", help="revision exported for the plugin copy")
    run.add_argument("--dry-run", action="store_true", help="seed the case in a throwaway folder and print the command; no model call")
    run.set_defaults(handler=command_run)
    regrade = commands.add_parser("regrade", help="re-score saved comparison answers and retain their original verdicts")
    regrade.add_argument("--out", required=True)
    regrade.add_argument("--dry-run", action="store_true", help="show pending judgments without calling models or writing results")
    regrade.set_defaults(handler=command_regrade)
    for name, handler in (("language-results", command_language_results), ("decide", command_decide),
                          ("records", command_records), ("ties", command_ties)):
        sub = commands.add_parser(name)
        sub.add_argument("--out", required=True)
        if name == "records":
            sub.add_argument("--deciding-case", action="append", choices=sorted(gr_cases.CASES), default=[],
                             help="require reps 1 and 2 at each recorded effort for this case, repeatable")
        elif name == "ties":
            sub.add_argument("--role", required=True, choices=sorted(ROLE_CANDIDATES))
        sub.set_defaults(handler=handler)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    sys.exit(main())
