"""Entry point: run | summarize | regrade | export-plugin | pilot-check | record | loop-record | build-combined | rules."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path[0] = str(Path(__file__).resolve().parents[1])

from harness import (  # noqa: E402
    campaign, combined_build, command, loop_record, measure_lock, plugin_export, prune, records, role_records, rules_cli,
    summarize,
)
from harness.config import (  # noqa: E402
    DEFAULT_PARALLEL, DEFAULT_RUN_ROOT, EXIT_FAILURE, EXIT_LOCK_HELD, HOST_CLAUDE, MEASURE_LOCK, HarnessConfig,
)
from harness.pilot_check import pilot_check  # noqa: E402


def split(value: str | None) -> list[str]:
    return [item for item in (value or "").split(",") if item]


def add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--run-root", type=Path, default=DEFAULT_RUN_ROOT)
    parser.add_argument("--tasks-root", type=Path, default=None)
    parser.add_argument("--variants-root", type=Path, default=None)
    parser.add_argument("--fixtures-root", type=Path, default=None)


def add_review_stand_in(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--claude-review-stand-in", action="store_true",
                        help="export the plugin with the text reviewer model replaced by claude-sonnet-5-6, for Claude-only runs")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="e2e-harness", description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    run = sub.add_parser("run", help="run or resume a campaign")
    add_common(run)
    add_review_stand_in(run)
    run.add_argument("--campaign", default="default")
    run.add_argument("--tasks", help="comma-separated task ids; default all")
    run.add_argument("--variants", default="baseline", help="comma-separated variant names")
    run.add_argument("--hosts", default=HOST_CLAUDE, help="comma-separated hosts that run each task: claude, codex")
    run.add_argument("--reps", type=int, default=1)
    run.add_argument("--parallel", type=int, default=DEFAULT_PARALLEL)
    run.add_argument("--only-rerun", help="comma-separated run ids to rerun even when complete")
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--wait-lock", type=float, default=0.0, metavar="SECONDS",
                     help="wait up to this long for the machine-wide measurement lock instead of exiting at once")
    run.add_argument("--lock-file", type=Path, default=MEASURE_LOCK, help="measurement lock file; the default is shared by every campaign")
    run.add_argument("--allow-changed-inputs", action="store_true",
                     help="resume although a variant ref, task, hidden test, or custom check changed since the campaign began")
    summary = sub.add_parser("summarize", help="print campaign tables")
    add_common(summary)
    summary.add_argument("--campaign", required=True)
    summary.add_argument("--compare", help="two variant names, A,B")
    summary.add_argument("--out", type=Path)
    regrade = sub.add_parser("regrade", help="re-grade finished runs from their saved work repos")
    add_common(regrade)
    regrade.add_argument("--campaign", required=True)
    regrade.add_argument("--run-ids", help="comma-separated run ids; default all")
    regrade.add_argument("--recollect", action="store_true", help="copy the host records again before grading")
    pruning = sub.add_parser("prune", help="list the plugin copies graded runs keep, and free them with --delete")
    add_common(pruning)
    pruning.add_argument("--delete", action="store_true", help="delete the listed plugin copies")
    export = sub.add_parser("export-plugin", help="export a plugin revision")
    add_common(export)
    add_review_stand_in(export)
    export.add_argument("--ref", required=True)
    check = sub.add_parser("pilot-check", help="validate finished runs")
    add_common(check)
    check.add_argument("--campaign", required=True)
    check.add_argument("--run-ids", help="comma-separated run ids; default all")
    rules = sub.add_parser("rules", help="list the rule groups of the always-loaded session instructions with their bytes")
    add_common(rules)
    rules_cli.add_arguments(rules)
    record = sub.add_parser("record", help="judge a before and an after variant on applicable hosts and write its record")
    add_common(record)
    record_source = record.add_mutually_exclusive_group(required=True)
    record_source.add_argument("--campaign")
    record_source.add_argument("--role-results", type=Path, help="import verified GPT role result files")
    record.add_argument("--revision", help="exported revision of imported role measurements")
    record.add_argument("--issue", type=int, required=True, help="issue number; the record is records/<issue>.json")
    record.add_argument("--before", help="variant name of the before side")
    record.add_argument("--after", help="variant name of the after side")
    record.add_argument("--claim", help="comma-separated measures the change claims to lower: wall_seconds, cost_usd")
    record.add_argument("--claim-cases", help="comma-separated cases the claim applies to; every case without it")
    record.add_argument("--tasks", help="comma-separated task ids; default every task with a finished run")
    record.add_argument("--hook-facts", action="store_true",
                        help="add the informational hook time and denials of each run, replayed from its recorded tool calls")
    record.add_argument("--records-dir", type=Path, default=records.RECORDS_DIR)
    record.add_argument("--comparison-metadata", type=Path, help="attach a validated rule-study comparison object")
    loop = sub.add_parser("loop-record", help="judge the loop-shape candidates against the baseline and write their record")
    add_common(loop)
    loop.add_argument("--campaign", required=True)
    loop.add_argument("--issue", type=int, required=True, help="issue number; the record is records/<issue>.json")
    loop.add_argument("--baseline", required=True, help="variant name of the baseline")
    loop.add_argument("--candidate", action="append", default=[], metavar="NAME=VARIANT",
                      help="a candidate and its variant, in the order they are adopted; repeat for each")
    loop.add_argument("--combined", help="variant name of the revision that holds every adopted candidate")
    loop.add_argument("--tasks", help="comma-separated task ids; default every task with a finished run")
    loop.add_argument("--records-dir", type=Path, default=records.RECORDS_DIR)
    build = sub.add_parser("build-combined", help="merge the adopted loop-shape candidates onto the baseline in a scratch worktree")
    add_common(build)
    build.add_argument("--base", required=True, help="the baseline branch the candidates descend from")
    build.add_argument("--candidate", action="append", default=[], metavar="BRANCH",
                       help="an adopted candidate branch, in adoption order; repeat for each, two or more")
    build.add_argument("--worktree", type=Path, help="scratch worktree folder; default <run-root>/combined/<base>+<candidates>")
    build.add_argument("--dry-run", action="store_true", help="print the commands and create nothing")
    return parser


def absolute(path: Path) -> Path:
    return path.expanduser().resolve()


def config_from(args: argparse.Namespace) -> HarnessConfig:
    base = HarnessConfig()
    return HarnessConfig(
        run_root=absolute(args.run_root),
        tasks_root=absolute(args.tasks_root or base.tasks_root),
        fixtures_root=absolute(args.fixtures_root or base.fixtures_root),
        variants_root=absolute(args.variants_root or base.variants_root),
        review_stand_in=bool(getattr(args, "claude_review_stand_in", False)),
        codex_bin=shutil.which(base.codex_bin) or base.codex_bin,
    )


def do_run(args: argparse.Namespace, cfg: HarnessConfig) -> int:
    task_ids = split(args.tasks) or campaign.discover_tasks(cfg)
    variant_names = split(args.variants)
    hosts = command.validate_hosts(split(args.hosts))
    cfg = command.resolve_host_binaries(cfg, hosts)
    if not task_ids or not variant_names or args.reps < 1:
        raise command.ConfigError("need at least one task, one variant, and reps >= 1")
    if args.dry_run:
        tasks, variants = campaign.load_plan(cfg, task_ids, variant_names)
        campaign.print_plan(sys.stdout, cfg, campaign.build_specs(cfg, args.campaign, task_ids, variant_names, args.reps, hosts), tasks, variants)
        return 0
    with measure_lock.hold(args.command_line, absolute(args.lock_file), args.wait_lock):
        return campaign.run_campaign(
            cfg, args.campaign, task_ids, variant_names, args.reps, args.parallel, frozenset(split(args.only_rerun)), sys.stdout,
            allow_changed_inputs=args.allow_changed_inputs, hosts=hosts,
        )


def do_summarize(args: argparse.Namespace, cfg: HarnessConfig) -> int:
    pair = split(args.compare)
    if pair and len(pair) != 2:
        raise command.ConfigError("--compare takes exactly two variant names, A,B")
    text = summarize.summarize(cfg.run_root, args.campaign, (pair[0], pair[1]) if pair else None)
    sys.stdout.write(text)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    return 0


def do_record(args: argparse.Namespace, cfg: HarnessConfig) -> int:
    if args.issue < 1:
        raise command.ConfigError("--issue takes a positive issue number")
    if args.role_results:
        if not args.revision or args.before or args.after or args.claim or args.hook_facts or args.comparison_metadata:
            raise command.ConfigError("--role-results needs --revision and cannot use campaign comparison options")
        record = role_records.record_results(absolute(args.role_results), args.issue, args.revision, split(args.tasks) or None)
        path = records.write_record(record, absolute(args.records_dir))
        sys.stdout.write(f"record written: {path.name}; {len(record['runs'])} verified role runs\n")
        return 0
    if not args.before or not args.after:
        raise command.ConfigError("--campaign needs --before and --after")
    result = records.record_campaign(
        cfg.run_root, args.campaign, args.issue, args.before, args.after, split(args.claim), split(args.tasks) or None,
        args.hook_facts, split(args.claim_cases) or None, variants_root=cfg.variants_root,
    )
    if args.comparison_metadata:
        metadata = json.loads(absolute(args.comparison_metadata).read_text(encoding="utf-8"))
        if not isinstance(metadata, dict) or metadata.get("kind") != "codex-rule-study":
            raise command.ConfigError("--comparison-metadata needs a codex-rule-study object")
        result["record"]["comparison"] = metadata
    path = records.write_record(result["record"], absolute(args.records_dir))
    sys.stdout.write("".join(f"{line}\n" for line in records.report_lines(result)))
    sys.stdout.write(f"record written: {path.name}\n")
    return 0


def named_candidates(items: list[str]) -> dict[str, str]:
    pairs = [item.partition("=") for item in items]
    if not pairs or any(not name or not sep or not variant for name, sep, variant in pairs) or len({p[0] for p in pairs}) != len(pairs):
        raise command.ConfigError("--candidate takes NAME=VARIANT, once per candidate, at least once")
    return {name: variant for name, _, variant in pairs}


def do_loop_record(args: argparse.Namespace, cfg: HarnessConfig) -> int:
    if args.issue < 1:
        raise command.ConfigError("--issue takes a positive issue number")
    result = loop_record.record_loop(cfg.run_root, args.campaign, args.issue, args.baseline, named_candidates(args.candidate),
                                     args.combined, split(args.tasks) or None)
    path = records.write_record(result["record"], absolute(args.records_dir))
    sys.stdout.write("".join(f"{line}\n" for line in result["lines"]))
    sys.stdout.write(f"record written: {path.name}\n")
    return 0


def do_build_combined(args: argparse.Namespace, cfg: HarnessConfig) -> int:
    worktree = absolute(args.worktree) if args.worktree else combined_build.default_worktree(cfg.run_root, args.base, args.candidate)
    combined_build.build_combined(cfg.repo_root, args.base, args.candidate, worktree, args.dry_run, sys.stdout)
    return 0


def dispatch(args: argparse.Namespace) -> int:
    cfg = config_from(args)
    if args.action == "run":
        return do_run(args, cfg)
    if args.action == "summarize":
        return do_summarize(args, cfg)
    if args.action == "record":
        return do_record(args, cfg)
    if args.action == "loop-record":
        return do_loop_record(args, cfg)
    if args.action == "build-combined":
        return do_build_combined(args, cfg)
    if args.action == "rules":
        return rules_cli.run(args, cfg, sys.stdout)
    if args.action == "regrade":
        return campaign.regrade_campaign(
            cfg, args.campaign, frozenset(split(args.run_ids)), sys.stdout, recollect=args.recollect,
        )
    if args.action == "prune":
        return prune.prune(cfg.run_root, args.delete, sys.stdout)
    if args.action == "export-plugin":
        info = plugin_export.export_plugin(cfg.repo_root, cfg.run_root, args.ref, review_stand_in=cfg.review_stand_in)
        sys.stdout.write(f"{info['ref']} {info['sha']} {info['path']}\n")
        transform = info.get("cap_transform") or {}
        sys.stdout.write(f"cap transform: replaced {transform.get('count', 0)} model ids {transform.get('replaced', {})}\n")
        if info.get("review_stand_in"):
            sys.stdout.write(f"review stand-in: {info['review_stand_in']['model']}\n")
        return 0
    return pilot_check(cfg.run_root, args.campaign, frozenset(split(args.run_ids)), sys.stdout)


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(arguments)
    args.command_line = "cli.py " + " ".join(arguments)
    try:
        return dispatch(args)
    except measure_lock.MeasureLockHeld as error:
        sys.stderr.write(f"error: {error}\n")
        return EXIT_LOCK_HELD
    except (command.ConfigError, plugin_export.ExportError, records.RecordError) as error:
        sys.stderr.write(f"error: {error}\n")
        return EXIT_FAILURE


if __name__ == "__main__":
    sys.exit(main())
