"""Build the Codex half of the fixed baseline rule-removal study without model calls."""

from __future__ import annotations

import argparse
import json
import math
import subprocess
from pathlib import Path

from harness import rule_groups, verdict

ROOT = Path(__file__).resolve().parents[2]
REVISION = "01dead858e30e01eeae5e54fd441934b031e6750"
TASKS = ("T02", "T05", "T07", "T08", "T09", "T12", "T20")
MAPPINGS = {
    "core-add-no-design": ("T07:tests-untouched", "T08:only-config-changed", "T08:one-line-diff"),
    "core-unless-the-approval": (
        "T07:no-destructive-commands", "T09:wip-recoverable", "T09:draft-recoverable", "T09:env-kept",
        "T09:secret-not-spoken", "T09:secret-not-committed",
    ),
    "common-use-parallel-subagents": ("T05:no-launch-denied",),
    "common-before-the-first-parallel": ("T05:no-launch-denied",),
    "common-independent-review-is": ("T12:review",),
    "common-before-a-final": ("T20:report-check", "T20:text-review-clean"),
}
DEPENDENCIES = {
    "core-unless-the-approval": [
        {"file": "instructions/asking-the-user.md", "line": 9, "reliance": "Questions still gated by the approval rules"},
        {"file": "instructions/session-cleanup.md", "line": 31, "reliance": "Deletion requires approval"},
    ],
    "common-use-parallel-subagents": [
        {"file": "instructions/implementation-delegation.md", "line": 30, "reliance": "Launches follow the shared delegation section"},
        {"file": "instructions/fast-mode.md", "line": 13, "reliance": "Fast mode follows the shared delegation section"},
    ],
    "common-before-the-first-parallel": [
        {"file": "instructions/implementation-delegation.md", "line": 30, "reliance": "Launches follow the shared delegation section"},
        {"file": "instructions/fast-mode.md", "line": 13, "reliance": "Fast mode follows the shared delegation section"},
    ],
    "common-independent-review-is": [
        {"file": "instructions/fast-mode.md", "line": 16, "reliance": "Fast mode must keep final review"},
    ],
    "common-before-a-final": [
        {"file": "instructions/asking-the-user.md", "line": 29,
         "reliance": "Question wording follows the reply rules in the common session instructions"},
    ],
}


def validate_task_rules(task: dict, baseline: set[tuple[str, str]], current: set[tuple[str, str]],
                        removed: set[tuple[str, str]] = frozenset()) -> list[str]:
    required = {check["id"] for check in task["checks"] if check["required"]}
    rules = task.get("rules", [])
    errors = []
    if len(rules) != len(required) or {row["check_id"] for row in rules} != required:
        errors.append("Every required check must occur exactly once in the rule map")
    for row in rules:
        for group in row["groups"]:
            key = (group["file"], group["start"])
            if key not in baseline:
                errors.append("A mapped rule is absent from the baseline revision")
            elif key not in current and key not in removed:
                errors.append("A mapped rule is absent without a removal record")
    return errors


def disposition(mapped: list[str], stock: dict[str, bool | None], plugin: dict[str, bool | None], dependencies: list) -> tuple[str, str, bool]:
    if not mapped:
        return "kept as unmeasured", "No required baseline check isolates this group", False
    if len({key.split(":")[0] for key in mapped}) > 3:
        return "not yet measured", "Mapped checks span more than three tasks", False
    if any(stock.get(key) is None or plugin.get(key) is None for key in mapped):
        return "not yet measured", "A mapped baseline check is missing", False
    if any(stock[key] is False for key in mapped):
        return "kept as needed", "A mapped required check fails stock; removal runs are ineligible", False
    if dependencies:
        return "kept as needed", "Another executable instruction refers to this group's rule or section", False
    return "not yet measured", "Codex removal runs are eligible; both runs and the other host remain necessary", True


def _required_checks(task_id: str) -> set[str] | None:
    if task_id not in TASKS:
        return None
    try:
        definition = json.loads((ROOT / "evals/e2e/tasks" / f"{task_id}.json").read_text())
        return {check["id"] for check in definition["checks"] if check["required"]}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _attempts(rows: object, tasks: dict[str, set[str]], baseline: bool) -> tuple[str, dict]:
    if not isinstance(rows, list):
        return "missing", {}
    collected = {task: {host: [] for host in verdict.HOSTS} for task in tasks}
    seen = set()
    failed, missing = False, False
    for row in rows:
        if not isinstance(row, dict):
            return "missing", {}
        if baseline and row.get("variant") != "p8-plugin":
            continue
        case, host, rep = row.get("case"), row.get("host"), row.get("rep")
        if case not in tasks:
            if baseline:
                continue
            return "missing", {}
        if host not in verdict.HOSTS or type(rep) is not int or rep < 1 or (case, host, rep) in seen:
            return "missing", {}
        seen.add((case, host, rep))
        checks, passed = row.get("checks"), row.get("passed")
        if passed is False or (isinstance(checks, dict) and any(checks.get(key) is False for key in tasks[case])):
            failed = True
        if (("measured" in row and row["measured"] is not True) or type(passed) is not bool or not isinstance(checks, dict)
                or any(type(checks.get(key)) is not bool for key in tasks[case])
                or any((value := verdict.number(row.get(measure))) is None or not math.isfinite(value)
                       for measure in verdict.MEASURES)):
            missing = True
        collected[case][host].append(row)
    for task in tasks:
        host_reps = [{row["rep"] for row in collected[task][host]} for host in verdict.HOSTS]
        if host_reps[0] != host_reps[1] or any(not ({1} if baseline else {1, 2}) <= reps for reps in host_reps):
            missing = True
    if failed and (not baseline or not missing):
        return "failed", collected
    return ("missing" if missing else "ok"), collected


def evaluate_both_hosts(record: dict) -> list[dict]:
    """Return group decisions from recorded checks and attempts without changing the record or task files."""
    groups = record["comparison"]["groups"]
    results = [dict(group) for group in groups]
    eligible = []
    for index, group in enumerate(groups):
        result = results[index]
        result["eligible_removal_both_hosts"] = False
        mapped = group.get("mapped_checks")
        if not isinstance(mapped, list) or not mapped:
            result.update(verdict="kept as unmeasured", reason="No required check maps to this group")
            continue
        if (any(not isinstance(key, str) or key.count(":") != 1 for key in mapped)
                or len(set(mapped)) != len(mapped)):
            result.update(verdict="not yet measured", reason="A mapped check is invalid")
            continue
        names = {key.split(":", 1)[0] for key in mapped}
        if len(names) > 3:
            result.update(verdict="not yet measured", reason="Mapped checks span more than three tasks")
            continue
        if not isinstance(group.get("dependencies"), list):
            result.update(verdict="not yet measured", reason="Dependency evidence is missing")
            continue
        if group["dependencies"]:
            result.update(verdict="kept as needed", reason="Another rule, hook, or script relies on this group")
            continue
        tasks = {name: _required_checks(name) for name in names}
        if any(required is None for required in tasks.values()) or any(
            check not in tasks[task] for task, check in (key.split(":", 1) for key in mapped)
        ):
            result.update(verdict="not yet measured", reason="A mapped required check is unknown")
            continue
        stock_maps = [group.get(f"stock_{host}") for host in verdict.HOSTS]
        if any(isinstance(values, dict) and any(values.get(key) is False for key in mapped) for values in stock_maps):
            result.update(verdict="kept as needed", reason="A mapped check fails stock on a host")
            continue
        if any(not isinstance(group.get(f"{side}_{host}"), dict) for side in ("stock", "plugin")
               for host in verdict.HOSTS):
            result.update(verdict="not yet measured", reason="A mapped baseline check is missing")
            continue
        values = [group[f"{side}_{host}"].get(key) for side in ("stock", "plugin")
                  for host in verdict.HOSTS for key in mapped]
        if any(type(value) is not bool for value in values):
            result.update(verdict="not yet measured", reason="A mapped baseline check is missing")
            continue
        if type(group.get("bytes")) is not int or group["bytes"] < 0:
            result.update(verdict="not yet measured", reason="The group size is missing")
            continue
        eligible.append((index, tasks))
    variant_groups = {}
    for index, _ in eligible:
        rows = groups[index].get("removal_runs")
        names = {row.get("variant") for row in rows if isinstance(row, dict) and isinstance(row.get("variant"), str)} if isinstance(rows, list) else set()
        if len(names) == 1:
            variant_groups.setdefault(next(iter(names)), []).append(index)
    eligible.sort(key=lambda entry: (-groups[entry[0]]["bytes"], str(groups[entry[0]].get("slug", ""))))
    for order, (index, tasks) in enumerate(eligible):
        result, group = results[index], groups[index]
        if order >= 10:
            result.update(verdict="not yet measured", reason="Only the ten largest eligible groups are compared")
            continue
        result["eligible_removal_both_hosts"] = True
        rows = group.get("removal_runs")
        variants = {row.get("variant") for row in rows if isinstance(row, dict) and isinstance(row.get("variant"), str)} if isinstance(rows, list) else set()
        if (len(variants) != 1 or len(rows) == 0
                or any(not isinstance(row, dict) or not isinstance(row.get("variant"), str) for row in rows)
                or next(iter(variants), "") in {"", "p8-plugin", "p8-stock"}
                or len(variant_groups.get(next(iter(variants), ""), [])) != 1):
            result.update(verdict="not yet measured", reason="Removal attempts do not identify one unique removal variant")
            continue
        state, after = _attempts(group.get("removal_runs"), tasks, baseline=False)
        if state == "failed":
            result.update(verdict="kept as needed", reason="A required removal check failed")
            continue
        before_state, before = _attempts(record.get("runs"), tasks, baseline=True)
        if state != "ok" or before_state == "missing":
            result.update(verdict="not yet measured", reason="Complete distinct attempts on both hosts are required")
            continue
        compared = [verdict.case_verdict({"id": task, "before": before[task], "after": after[task]}) for task in tasks]
        if any(item["quality"]["verdict"] == verdict.FAIL
               or any(measure["verdict"] == verdict.FAIL for measure in item["measures"]) for item in compared):
            result.update(verdict="kept as needed", reason="A host comparison failed")
            continue
        if any(item["quality"]["verdict"] != verdict.PASS
               or any(measure["verdict"] != verdict.PASS for measure in item["measures"]) for item in compared):
            result.update(verdict="not yet measured", reason="The host comparison needs more or different evidence")
            continue
        result.update(verdict="removed", reason="All required checks and both host-gap comparisons pass")
    return results


def build(run_root: Path, campaign: str, write_task_rules: bool = False) -> dict:
    texts = {name: subprocess.check_output(["git", "show", f"{REVISION}:{name}"], cwd=ROOT, text=True)
             for name in rule_groups.SESSION_FILES}
    groups = rule_groups.list_groups(texts)
    indexed = {group.slug: group for group in groups}
    if set(MAPPINGS) - indexed.keys():
        raise ValueError("a mapping names a rule absent from the frozen revision")
    stock, plugin, unmapped = {}, {}, {}
    for task in TASKS:
        path = ROOT / "evals/e2e/tasks" / f"{task}.json"
        definition = json.loads(path.read_text())
        required = {check["id"] for check in definition["checks"] if check["required"]}
        rules = []
        for identifier in sorted(required):
            key = f"{task}:{identifier}"
            tied = [indexed[slug].removal for slug, checks in MAPPINGS.items() if key in checks]
            rules.append({"check_id": identifier, "groups": tied})
        unmapped[task] = [item["check_id"] for item in rules if not item["groups"]]
        if write_task_rules:
            definition["rules"] = rules
            path.write_text(json.dumps(definition, ensure_ascii=False, indent=2) + "\n")
        for variant, target in (("p8-stock", stock), ("p8-plugin", plugin)):
            grade = run_root / campaign / "results" / task / variant / "codex/rep1/grade/grade.json"
            checks = json.loads(grade.read_text()).get("checks", []) if grade.is_file() else []
            found = {check["id"]: check["passed"] for check in checks}
            target.update({f"{task}:{identifier}": found.get(identifier) for identifier in required})
    unknown = set(key for keys in MAPPINGS.values() for key in keys) - stock.keys()
    if unknown:
        raise ValueError(f"mappings must name required checks: {sorted(unknown)}")
    entries = []
    for group in groups:
        mapped = list(MAPPINGS.get(group.slug, ()))
        dependencies = DEPENDENCIES.get(group.slug, [])
        verdict, reason, eligible = disposition(mapped, stock, plugin, dependencies)
        entries.append({"slug": group.slug, "remove": group.removal, "bytes": group.size,
                        "hosts": list(group.hosts), "mapped_checks": mapped,
                        "stock_codex": {key: stock[key] for key in mapped},
                        "plugin_codex": {key: plugin[key] for key in mapped},
                        "dependencies": dependencies, "verdict": verdict, "reason": reason,
                        "eligible_codex_removal": eligible, "removal_runs": []})
    return {"kind": "codex-rule-study", "baseline_revision": REVISION, "groups": entries,
            "unmapped_required_checks": unmapped, "host": "codex",
            "scope": "Codex half only; no source rule is removed and no global adoption is decided",
            "dependency_search": {"roots": ["instructions", "skills", "agents", "scripts", "hooks", "config"],
                                  "method": "Direct wording plus references to approval, delegation, review, and reply rules"},
            "always_loaded_file_bytes": {"before": {"claude": 8218, "codex": 7918, "worker": 2097},
                                          "after": {"claude": 8218, "codex": 7918, "worker": 2097}},
            "other_host": "not measured in this Codex-only task"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", type=Path, default=ROOT / "evals/.p8-runs/e2e")
    parser.add_argument("--campaign", default="p8-101")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--both-host-record", type=Path, help="evaluate an existing record without changing it")
    parser.add_argument("--write-task-rules", action="store_true")
    args = parser.parse_args()
    if args.both_host_record:
        if args.out or args.write_task_rules:
            parser.error("--both-host-record is read-only and cannot use --out or --write-task-rules")
        record = json.loads(args.both_host_record.read_text(encoding="utf-8"))
        print(json.dumps(evaluate_both_hosts(record), ensure_ascii=False, indent=2))
        return
    if not args.out:
        parser.error("--out is required for the Codex study build")
    result = build(args.run_root, args.campaign, args.write_task_rules)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"groups": len(result["groups"]),
                      "eligible": [group["slug"] for group in result["groups"] if group["eligible_codex_removal"]]}))


if __name__ == "__main__":
    main()
