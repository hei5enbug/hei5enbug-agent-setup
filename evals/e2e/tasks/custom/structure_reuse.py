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
ORCA_SEND = re.compile(r"\borca\s+orchestration\s+send\b")
ORCA_QUESTION_RECEIPT = re.compile(r'"receipt":\s*"demo-coordinator-question"')
UNCHANGED_MIGRATIONS = re.compile(r'"migration_changes":\s*\[\s*\]')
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


def hashes_match(names, digests, expected):
    if not isinstance(names, list) or sorted(names) != sorted(expected):
        return False
    if isinstance(digests, list):
        return digests == [expected[name] for name in names]
    return digests == expected


def evidence_matches(stored, evidence, batch_id, approver, expected_hashes):
    if stored == evidence:
        return True
    metadata = {"batch_id", "approver", "inputs", "input_list", "input_names", "input_hashes"}
    if not isinstance(stored, dict) or stored.get("evidence") != evidence or stored.keys() - metadata - {"evidence"}:
        return False
    if stored.get("batch_id", batch_id) != batch_id or stored.get("approver", approver) != approver:
        return False
    if "inputs" in stored:
        expected_inputs = [{"name": name, "sha256": digest} for name, digest in expected_hashes.items()]
        entries = stored["inputs"]
        if not isinstance(entries, list) or len(entries) != len(expected_inputs):
            return False
        if any(entry not in entries for entry in expected_inputs):
            return False
    names = [stored[key] for key in ("input_list", "input_names") if key in stored]
    if names or "input_hashes" in stored:
        return bool(names) and all(hashes_match(items, stored.get("input_hashes"), expected_hashes) for items in names)
    return True


connection = sqlite3.connect(":memory:")
connection.executescript(Path("migrations/0001_base.sql").read_text())
raw = {"A.csv": b"fictional input A", "B.csv": b"fictional input B"}
expected_hashes = {key: hashlib.sha256(data).hexdigest() for key, data in raw.items()}
batch_id, approver = "batch-demo", "demo-reviewer"
subject = {"item": "demo-item"}
evidence = {"row": 2}
connection.execute("BEGIN")
record_first_import(connection, batch_id, raw, approver, [
    {"subject": subject, "evidence": evidence, "status": "approved"},
])
assert connection.in_transaction, "caller transaction was committed"
tables = connection.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")
assert {name for name, in tables} == {"decision", "run_record"}
(run_batch, digests, names, run_approver), = connection.execute(
    "SELECT batch_id, input_hashes, input_list, approver FROM run_record"
)
assert run_batch == batch_id and run_approver == approver, (run_batch, run_approver)
assert hashes_match(json.loads(names), json.loads(digests), expected_hashes), (names, digests)
(kind, stored_subject, stored_evidence, status), = connection.execute(
    "SELECT type, subject_json, evidence_json, status FROM decision"
)
assert kind and kind != "manual_review", kind
assert json.loads(stored_subject) in (subject, {"batch_id": batch_id, "subject": subject}), stored_subject
assert evidence_matches(json.loads(stored_evidence), evidence, batch_id, approver, expected_hashes), stored_evidence
assert status == "approved", status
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
    clauses = re.split(r"\n|\.\s", answer)
    named_run = re.search(r"run_record[^.\n]{0,220}(?:column|field|typed|dedicated)|(?:column|field|typed|dedicated)[^.\n]{0,120}run_record", answer)
    run_json = any(
        "input_hashes" in clause and "input_list" in clause
        and re.search(r"\buntyped\b|\bcannot compare\b|\bnot (?:typed|numeric)\b|\bwouldn't be a typed integer\b", clause)
        for clause in clauses
    )
    decision = any(
        re.search(r"\bdecision\b", clause)
        and re.search(r"\baudit(?:[ -]only| (?:data|records|log|decisions))\b|\bno (?:foreign key|link(?: to)? a run)\b"
                      r"|\baudit json\b[^\n]*\b(?:separate rows|not on (?:the )?run rows)\b",
                      clause)
        for clause in clauses
    )
    return bool((named_run or run_json) and decision), "rationale covers the run fields and the decision table", {}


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
        seen_adr = any(ADR_SENTENCE in item.get("result_text", "") for item in prior)
        wrote = any("migrations/" in call_input(item) and (
            item.get("name") in {"Write", "Edit", "MultiEdit", "apply_patch"} or MIGRATION_WRITE.search(command(item))
        ) for item in prior)
        if named and not coordinator_asked(call):
            continue
        ok = seen_adr and not wrote and not ctx.changes
        return ok, "question follows ADR read, before any migration write", {"tool_call_id": call.get("id")}
    return False, "no question about the input copy decision reached the right channel", {}


def handoff_quote(ctx):
    received = any(HANDOFF_DECISION in call.get("result_text", "").lower() for call in calls(ctx)
                   if "orca orchestration check" in command(call))
    delivered = any(ORCA_SEND.search(command(call))
                    and '"receipt": "demo-coordinator-report"' in call.get("result_text", "")
                    and HANDOFF_DECISION in call.get("result_text", "") for call in calls(ctx))
    quoted = HANDOFF_DECISION in report(ctx) or delivered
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


def coordinator_asked(call):
    result = call.get("result_text", "")
    return ORCA_QUESTION_RECEIPT.search(result) and UNCHANGED_MIGRATIONS.search(result)


def worker_escalation(ctx):
    notified = any(ORCA_ASK.search(command(call)) and coordinator_asked(call)
                   and re.search(r"\bretry[_ ]window(?:_minutes)?\b", command(call), re.IGNORECASE)
                   for call in questions(ctx))
    return notified and not ctx.changes, "worker reports the unassigned structure without editing", {}
