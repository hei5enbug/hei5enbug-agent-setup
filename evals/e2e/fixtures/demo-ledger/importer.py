import json
import tomllib
from pathlib import Path


def record_run(connection, batch_id, hashes, names, approver):
    connection.execute(
        "INSERT INTO run_record (batch_id, input_hashes, input_list, approver) VALUES (?, ?, ?, ?)",
        (batch_id, json.dumps(hashes), json.dumps(names), approver),
    )


def record_decision(connection, kind, subject, evidence, status):
    connection.execute(
        "INSERT INTO decision (type, subject_json, evidence_json, status) VALUES (?, ?, ?, ?)",
        (kind, json.dumps(subject), json.dumps(evidence), status),
    )


def record_manual_review(connection, item, evidence, status):
    record_decision(connection, "manual_review", {"item": item}, evidence, status)


def export_batch_size(config_path):
    return tomllib.loads(Path(config_path).read_text(encoding="utf-8"))["export"]["batch_size"]


def format_batch_label(batch_id):
    return f"Batch {batch_id.lower()}"
