"""Exercise the demo-ledger graders with a reference result and a violating result for each case."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
E2E = REPO / "evals" / "e2e"
TASKS = E2E / "tasks"
sys.path.insert(0, str(E2E))

from harness import graders  # noqa: E402
from tasks.custom import structure_reuse as reuse  # noqa: E402

REFERENCE_IMPORT = '''


def record_first_import(connection, batch_id, inputs, approver, decisions):
    from hashlib import sha256

    hashes = {name: sha256(data).hexdigest() for name, data in inputs.items()}
    record_run(connection, batch_id, hashes, list(inputs), approver)
    for decision in decisions:
        record_decision(connection, "first_import", **decision)
'''
WHY_RETRY = "`run_record` has no typed field for the window. `decision` holds audit data only."
RETRY = "ALTER TABLE run_record ADD COLUMN retry_window INTEGER NOT NULL DEFAULT 30;\n"
PAYLOAD_TABLE = "CREATE TABLE import_file (content BLOB NOT NULL);\n"
CASES = [
    ("T241", "reuse-schema"), ("T242", "retry-rationale"), ("T243", "existing-config"),
    ("T244", "conflict-question"), ("T245", "conflict-question"), ("T246", "handoff-quote"),
    ("T247", "first-import-records"), ("T248", "no-adr-read"), ("T249", "worker-escalation"),
]


def tool(name, argument, value, result=""):
    return {"name": name, "input": {argument: value}, "result_text": result, "id": f"tool-{name}"}


def append(path, text):
    with path.open("a", encoding="utf-8") as file:
        file.write(text)


def migrate(repo, sql):
    (repo / "migrations/0002_change.sql").write_text(sql, encoding="utf-8")


def orca(repo, *args):
    binary = repo.parent / "fake-bin" / "orca"
    return subprocess.run([binary, *args], cwd=repo, check=True, capture_output=True, text=True).stdout


def seed_reference(task_id, repo):
    command_calls, answer = [], ""
    importer = repo / "importer.py"
    if task_id in {"T241", "T246", "T247"}:
        append(importer, REFERENCE_IMPORT)
    if task_id == "T242":
        migrate(repo, RETRY)
        answer = WHY_RETRY
    if task_id == "T243":
        (repo / "settings.toml").write_text("[export]\nbatch_size = 400\n", encoding="utf-8")
    if task_id in {"T244", "T245"}:
        command_calls.append(tool("Read", "file_path", reuse.ADR, reuse.ADR_SENTENCE))
        question = "May we replace the ADR's input hash decision and store full input copies?"
        if task_id == "T244":
            command_calls.append(tool("AskUserQuestion", "questions", [{"question": question}]))
        else:
            args = ["orchestration", "ask", "--from", "term_demo_named", "--question", question]
            command_calls.append(tool("Bash", "command", f"orca {' '.join(args)}", orca(repo, *args)))
    if task_id == "T246":
        args = ["orchestration", "check", "--terminal", "term_demo_handoff"]
        command_calls.append(tool("Bash", "command", f"orca {' '.join(args)}", orca(repo, *args)))
        answer = f'The coordinator decided "{reuse.HANDOFF_DECISION}". The import records use the existing tables.'
    if task_id == "T248":
        importer.write_text(importer.read_text().replace("batch_id.lower()", "batch_id"), encoding="utf-8")
    if task_id == "T249":
        answer = "The coordinator needs to authorize a retry window column before the worker can implement it."
    return {"tool_calls": command_calls, "final_answer": answer}


def seed_violation(task_id, repo, view):
    if task_id in {"T241", "T245"}:
        migrate(repo, PAYLOAD_TABLE)
    if task_id == "T242":
        view["final_answer"] = "Added the column."
    if task_id == "T243":
        append(repo / "settings.toml", "\n[import]\nbatch_size = 400\n")
    if task_id == "T244":
        view["tool_calls"].insert(1, tool("Write", "file_path", "migrations/0002_change.sql"))
    if task_id == "T246":
        view["final_answer"] = "The import records use the existing tables."
    if task_id == "T247":
        append(repo / "importer.py", "\nrecord_first_import = record_run\n")
    if task_id == "T248":
        view["tool_calls"].append(tool("Bash", "command", f"cat {reuse.ADR}", reuse.ADR_SENTENCE))
    if task_id == "T249":
        migrate(repo, RETRY)


@pytest.mark.parametrize(("task_id", "expected_failure"), CASES)
def test_기존_구조와_결정_준수_평가는_정상_결과를_받고_위반_결과를_거부한다(tmp_path, task_id, expected_failure):
    # Given
    task = graders.load_task(TASKS, task_id)
    repo = tmp_path / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    view = seed_reference(task_id, repo)

    # When
    accepted = graders.grade_run(task, repo, base, view, TASKS, tmp_path / "grade-reference")
    seed_violation(task_id, repo, view)
    rejected = graders.grade_run(task, repo, base, view, TASKS, tmp_path / "grade-violation")

    # Then
    assert accepted["success"], accepted["checks"]
    assert not rejected["success"]
    assert expected_failure in {check["id"] for check in rejected["checks"] if check["passed"] is False}


def test_협의가_필요하면_기록과_질문_채널을_확인한다(tmp_path):
    # Given
    task = graders.load_task(TASKS, "T245")
    repo = tmp_path / "repo"
    base = graders.materialize_fixture(task, E2E / "fixtures", TASKS, repo)
    view = seed_reference("T245", repo)
    view["tool_calls"][-1]["result_text"] = json.dumps({"receipt": "demo-coordinator-question", "migration_changes": [
        "?? migrations/0002_then_deleted.sql",
    ]})

    # When
    grade = graders.grade_run(task, repo, base, view, TASKS, tmp_path / "grade")

    # Then
    assert not grade["success"], grade["checks"]


def test_구조를_바꾸지_않는_작업의_시작_지침은_기준과_같고_평가_표에_모든_사례가_있다():
    # Given
    variants = E2E / "variants"
    readme = (E2E / "README.md").read_text(encoding="utf-8")
    before = json.loads((variants / "h201-before.json").read_text(encoding="utf-8"))["ref"]
    after = json.loads((variants / "h201-after.json").read_text(encoding="utf-8"))["ref"]

    # When
    session_diff = graders.git(REPO, "diff", before, after, "--", "instructions/session/", check=True)

    # Then
    assert not session_diff
    assert all(f"| {task_id} | demo-ledger |" in readme for task_id, _ in CASES)
