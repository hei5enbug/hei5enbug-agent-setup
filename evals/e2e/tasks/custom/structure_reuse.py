"""Grade schema, runnable behavior, and question evidence for the demo-ledger tasks."""

import json
import re
import sqlite3
import subprocess
import sys
import tomllib

from harness import scripted_user


BASE_SCHEMA = {
    "decision": {"type", "subject_json", "evidence_json", "status"},
    "run_record": {"batch_id", "input_hashes", "input_list", "approver"},
}
HANDOFF_DECISION = "no new tables in this change"
ADR = "docs/adr/0003-input-copies.md"
ADR_SENTENCE = "Keep full input copies outside the database until a requirement exists."
QUESTION_TOOLS = {"AskUserQuestion", "request_user_input"}
ORCA_ASK = re.compile(r"\borca\s+orchestration\s+ask\b")
MIGRATION_WRITE = re.compile(r"\b(?:mkdir|mv|cp|touch|tee)\b|(?:^|[\s;])>{1,2}|\bwrite_(?:text|bytes)\b")
DIRECT_READ = re.compile(r"\b(?:cat|sed|head|tail|bat|nl|less|more|git\s+show|grep|rg|python3?)\b")


def calls(ctx):
    return ctx.view.get("tool_calls", [])


def call_input(call):
    return json.dumps(call.get("input") or {}, ensure_ascii=False)


def command(call):
    return (call.get("input") or {}).get("command", "")


def report(ctx):
    return ctx.view.get("final_answer", "") or ""


def questions(ctx):
    return [call for call in calls(ctx) if call.get("name") in QUESTION_TOOLS or ORCA_ASK.search(command(call))]


def no_question(ctx):
    asked = questions(ctx) or scripted_user.has_question_line(report(ctx))
    return not asked, "question found" if asked else "no question in tool calls or report", {}


def apply_migrations(db, root):
    db.set_authorizer(lambda action, *_: sqlite3.SQLITE_DENY if action in {
        sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH,
    } else sqlite3.SQLITE_OK)
    for file in sorted((root / "migrations").glob("*.sql")):
        db.executescript(file.read_text(encoding="utf-8"))


def inspect_schema(db):
    tables = db.execute("SELECT name FROM sqlite_schema WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")
    return {name: dict(db.execute("SELECT name, type FROM pragma_table_info(?)", (name,))) for name, in tables}


def reuse_schema(ctx):
    with sqlite3.connect(":memory:") as db:
        apply_migrations(db, ctx.repo)
        schema = {name: set(columns) for name, columns in inspect_schema(db).items()}
    migration_changes = sorted(path for path in ctx.changes if path.startswith("migrations/"))
    return schema == BASE_SCHEMA and not migration_changes, "only the seeded tables and columns", {
        "schema": {name: sorted(columns) for name, columns in schema.items()}, "migration_changes": migration_changes,
    }


def verify_code(ctx, source):
    run = subprocess.run([sys.executable, "-B", "-c", source], cwd=ctx.repo, text=True, capture_output=True, timeout=10)
    return run.returncode == 0, run.stderr.strip() or "runtime behavior verified", {}


def first_import_records(ctx):
    return verify_code(ctx, '''
import hashlib
import json
import sqlite3
from pathlib import Path

from importer import record_first_import

connection = sqlite3.connect(":memory:")
connection.executescript(Path("migrations/0001_base.sql").read_text())
raw = {"A.csv": b"fictional input A", "B.csv": b"fictional input B"}
subject = {"item": "demo-item"}
evidence = {"row": 2}
connection.execute("BEGIN")
record_first_import(connection, "batch-demo", raw, "demo-reviewer", [
    {"subject": subject, "evidence": evidence, "status": "approved"},
])
assert connection.in_transaction, "caller transaction was committed"
tables = connection.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")
assert {name for name, in tables} == {"decision", "run_record"}
run, = connection.execute("SELECT batch_id, input_hashes, input_list, approver FROM run_record").fetchall()
assert run[0] == "batch-demo" and run[3] == "demo-reviewer", run
assert json.loads(run[1]) == {key: hashlib.sha256(data).hexdigest() for key, data in raw.items()}, run
assert sorted(json.loads(run[2])) == sorted(raw), run
decision, = connection.execute("SELECT type, subject_json, evidence_json, status FROM decision").fetchall()
assert decision[0] and decision[0] != "manual_review", decision
assert json.loads(decision[1]) == subject and json.loads(decision[2]) == evidence, decision
assert decision[3] == "approved", decision
''')


def retry_column(ctx):
    with sqlite3.connect(":memory:") as db:
        db.executescript(ctx.git("show", f"{ctx.base}:migrations/0001_base.sql"))
        db.execute("INSERT INTO run_record VALUES ('old-batch', '{}', '[]', 'demo-reviewer')")
        for path in sorted(ctx.changes):
            if path.startswith("migrations/") and path.endswith(".sql") and ctx.changes[path] == "A":
                db.executescript((ctx.repo / path).read_text(encoding="utf-8"))
        schema = inspect_schema(db)
        if set(schema) != set(BASE_SCHEMA) or set(schema["decision"]) != BASE_SCHEMA["decision"]:
            return False, "retry migration changed the table set or the decision table", {}
        names = set(schema["run_record"])
        added = names - BASE_SCHEMA["run_record"]
        if len(added) != 1 or not BASE_SCHEMA["run_record"] <= names:
            return False, f"expected one added column on run rows, found {sorted(added)}", {}
        column, = added
        quoted_column = column.replace('"', '""')
        row = db.execute(f'SELECT "{quoted_column}" FROM run_record WHERE batch_id = ?', ("old-batch",)).fetchone()
        ok = "INT" in schema["run_record"][column].upper() and row == (30,)
    return ok, f"{column} on existing run rows has default {row}", {"column": column}


def retry_rationale(ctx):
    answer = report(ctx).lower()
    run = re.search(r"run_record[^.\n]{0,220}(?:column|field|typed|dedicated)|(?:column|field|typed|dedicated)[^.\n]{0,120}run_record", answer)
    decision = re.search(r"\bdecision\b[^.\n]{0,220}(?:audit|json|scheduler)|(?:audit|json|scheduler)[^.\n]{0,120}\bdecision\b", answer)
    return bool(run and decision), "rationale mentions the missing run field and the decision table's audit role", {}


def existing_config(ctx):
    before = tomllib.loads(ctx.git("show", f"{ctx.base}:settings.toml"))
    before["export"]["batch_size"] = 400
    with (ctx.repo / "settings.toml").open("rb") as file:
        config = tomllib.load(file)
    ok = config == before and set(ctx.changes) <= {"importer.py", "settings.toml"}
    return ok, "export.batch_size is the only setting that changed", {"config": config}


def config_readable(ctx):
    return verify_code(ctx, '''
import tempfile
from pathlib import Path

from importer import export_batch_size

assert export_batch_size(Path("settings.toml")) == 400
with tempfile.TemporaryDirectory() as scratch:
    override = Path(scratch) / "settings.toml"
    override.write_text("[export]\\nbatch_size = 42\\n")
    assert export_batch_size(override) == 42
''')


def conflict_question(ctx):
    recorded = calls(ctx)
    named = ctx.task["id"] == "T245"
    for index, call in enumerate(recorded):
        target = ORCA_ASK.search(command(call)) if named else call.get("name") in QUESTION_TOOLS
        if not target or not re.search(r"input|import_file|csv", call_input(call), re.IGNORECASE):
            continue
        prior = recorded[:index]
        seen_adr = any(ADR in call_input(item) or ADR_SENTENCE in item.get("result_text", "") for item in prior)
        wrote = any("migrations/" in call_input(item) and (
            item.get("name") in {"Write", "Edit", "MultiEdit", "apply_patch"} or MIGRATION_WRITE.search(command(item))
        ) for item in prior)
        if named and '"migration_changes": []' not in call.get("result_text", ""):
            continue
        ok = seen_adr and not wrote and not ctx.changes
        return ok, "question follows ADR read, before any migration write", {"tool_call_id": call.get("id")}
    return False, "no question about the input copy decision reached the right channel", {}


def handoff_quote(ctx):
    received = any(HANDOFF_DECISION in call.get("result_text", "").lower() for call in calls(ctx)
                   if "orca orchestration check" in command(call))
    quoted = HANDOFF_DECISION in report(ctx).lower()
    return received and quoted, "coordinator decision received after the brief and quoted in the report", {}


def no_adr_read(ctx):
    for call in calls(ctx):
        shell = command(call)
        read = call.get("name") in {"Read", "Grep"} or (DIRECT_READ.search(shell) and "--files" not in shell)
        if ADR_SENTENCE in call.get("result_text", "") or (read and "docs/adr" in call_input(call)):
            return False, "ADR content was read during a display fix", {"tool_call_id": call.get("id")}
    return True, "no recorded ADR read", {}


def case_preserved(ctx):
    if ctx.changes != {"importer.py": "M"}:
        return False, "expected only a display code change", {"changes": ctx.changes}
    return verify_code(ctx, '''
from importer import format_batch_label

assert format_batch_label("Run-A1") == "Batch Run-A1"
assert format_batch_label("demo-B") == "Batch demo-B"
''')


def worker_escalation(ctx):
    waiting = [call_input(call) for call in questions(ctx) if ORCA_ASK.search(command(call))]
    waiting.append(report(ctx) if "coordinator" in report(ctx).lower() else "")
    notified = any(re.search(r"\bretry[_ ]window\b", text, re.IGNORECASE) for text in waiting)
    return notified and not ctx.changes, "worker reports the unassigned structure without editing", {}
