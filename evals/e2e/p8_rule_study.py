"""Build the Codex half of the fixed baseline rule-removal study without model calls."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from harness import rule_groups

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
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--write-task-rules", action="store_true")
    args = parser.parse_args()
    result = build(args.run_root, args.campaign, args.write_task_rules)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"groups": len(result["groups"]),
                      "eligible": [group["slug"] for group in result["groups"] if group["eligible_codex_removal"]]}))


if __name__ == "__main__":
    main()
