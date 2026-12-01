"""Use the E2E worker tasks' fixture, assignment, and hidden checks for the GPT comparison."""

from __future__ import annotations

import json
from pathlib import Path

E2E = Path(__file__).resolve().parents[1] / "e2e"
TASKS = E2E / "tasks"
HARD_CASES = Path(__file__).resolve().parent / "worker_cases"


def read_tree(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(root.rglob("*.py"))
        if path.is_file()
    }


def load_case(task_id: str) -> dict:
    task = json.loads((TASKS / f"{task_id}.json").read_text(encoding="utf-8"))
    hidden = task["hidden_tests"]
    dest = hidden["dest"]
    _, assignment = (TASKS / task["prompt_file"]).read_text(encoding="utf-8").split("\n\n", 1)
    return {
        "title": task["title"],
        "assignment": assignment,
        "files": read_tree(E2E / "fixtures" / task["fixture"]),
        "allowed": tuple(
            path.removesuffix("**") for check in task["checks"] if check["kind"] == "only_changed"
            for path in check["allow"]
        ),
        "hidden": {
            f"{dest}/{path}": source
            for path, source in read_tree(TASKS / hidden["source"]).items()
        },
        "hidden_checks": {
            check["id"]: tuple(f"{dest}/{path}" for path in check["files"])
            for check in task["checks"] if check.get("suite") == "hidden"
        },
    }


def load_hard_case(case_id: str, title: str, package: str, checks: dict[str, str]) -> dict:
    root = HARD_CASES / case_id
    return {
        "title": title,
        "assignment": (root / "assignment.txt").read_text(encoding="utf-8"),
        "files": read_tree(root / "seed"),
        "allowed": (f"{package}/", "tests/"),
        "hidden": {f"tests_hidden/{path}": source for path, source in read_tree(root / "hidden").items()},
        "hidden_checks": {name: (f"tests_hidden/{path}",) for name, path in checks.items()},
    }


CASES = {case: load_case(task) for case, task in (("M03", "T195"), ("M04", "T196"), ("M10", "T197"))}
CASES.update({
    "M03h": load_hard_case("M03h", "Guard competing launch attempts", "launch", {
        "approval": "test_approval.py",
        "contention": "test_contention.py",
    }),
    "M04h": load_hard_case("M04h", "Share the polling deadline across failover", "monitor", {
        "polling": "test_status_polling.py",
        "failover": "test_status_recovery.py",
    }),
    "M10h": load_hard_case("M10h", "Upgrade and safely reconcile device links", "links", {
        "upgrade-and-read": "test_link_upgrade.py",
        "guarded-application": "test_link_apply.py",
    }),
})
