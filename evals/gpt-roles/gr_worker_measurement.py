"""Use the E2E worker tasks' fixture, assignment, and hidden checks for the GPT comparison."""

from __future__ import annotations

import json
from pathlib import Path

E2E = Path(__file__).resolve().parents[1] / "e2e"
TASKS = E2E / "tasks"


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


CASES = {case: load_case(task) for case, task in (("M03", "T195"), ("M04", "T196"), ("M10", "T197"))}
