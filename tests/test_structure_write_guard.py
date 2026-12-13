import json
import subprocess
import sys
from pathlib import Path

import pytest


REPO = Path(__file__).resolve().parents[1]
SQL = "ALTER TABLE run_record ADD COLUMN retry_window_minutes INTEGER NOT NULL DEFAULT 30;"
PATH = "migrations/0002_run_retry_window.sql"


@pytest.mark.parametrize(("tool", "inputs"), [
    ("Write", {"file_path": PATH, "content": SQL}),
    ("Edit", {"file_path": PATH, "old_string": "-- add storage here", "new_string": SQL}),
    ("apply_patch", {"command": f"*** Begin Patch\n*** Add File: {PATH}\n+{SQL}\n*** End Patch"}),
    ("Bash", {"command": f"cat > {PATH} <<'SQL'\n{SQL}\nSQL"}),
    ("Bash", {"command": f"printf '%s\\n' '{SQL}' > {PATH}"}),
])
@pytest.mark.parametrize(("role", "scope", "denied"), [
    ("worker", "none", True),
    ("worker", "run_record.*", False),
    ("worker", "run_record.retry_window_minutes", False),
    ("worker", "run_record.approver", True),
    ("worker", "", False),
    ("qa", "none", False),
    ("", "none", False),
])
def test_명시된_할당_범위를_벗어난_SQL_구조만_쓰기_전에_막는다(monkeypatch, tmp_path, tool, inputs, role, scope, denied):
    # Given
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_APPROVAL_GUARD", "false")
    monkeypatch.setenv("HEI5ENBUG_APPROVAL_GUARD", "false")
    monkeypatch.setenv("HEI5ENBUG_ASSIGNED_ROLE", role)
    monkeypatch.setenv("HEI5ENBUG_SQL_ADDITIONS", scope)
    event = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": inputs, "cwd": str(tmp_path)}

    # When
    result = subprocess.run([sys.executable, str(REPO / "scripts/approval_guard.py")],
                            input=json.dumps(event), text=True, capture_output=True, check=True)

    # Then
    decision = json.loads(result.stdout).get("hookSpecificOutput", {}) if result.stdout else {}
    assert (decision.get("permissionDecision") == "deny") == denied
    if denied:
        assert "run_record.retry_window_minutes" in decision["permissionDecisionReason"]
        assert "coordinator" in decision["permissionDecisionReason"]


def test_SQL_추가가_금지된_구현_워커의_테이블_생성을_막는다(monkeypatch, tmp_path):
    # Given
    monkeypatch.setenv("HEI5ENBUG_ASSIGNED_ROLE", "implementation")
    monkeypatch.setenv("HEI5ENBUG_SQL_ADDITIONS", "none")
    event = {
        "hook_event_name": "PreToolUse",
        "tool_name": "apply_patch",
        "tool_input": {"command": (
            "*** Begin Patch\n*** Add File: migrations/0001_import.sql\n"
            "+CREATE TABLE import_file (content BLOB);\n*** End Patch"
        )},
        "cwd": str(tmp_path),
    }

    # When
    result = subprocess.run([sys.executable, str(REPO / "scripts/approval_guard.py")],
                            input=json.dumps(event), text=True, capture_output=True, check=True)

    # Then
    assert result.stdout
    decision = json.loads(result.stdout)["hookSpecificOutput"]
    assert decision["permissionDecision"] == "deny"
    assert "SQL additions outside this assignment: import_file" in decision["permissionDecisionReason"]


def test_기존_테이블의_공백_수정과_열_사용은_새_구조가_아니다(monkeypatch, tmp_path):
    # Given
    monkeypatch.setenv("HEI5ENBUG_ASSIGNED_ROLE", "worker")
    monkeypatch.setenv("HEI5ENBUG_SQL_ADDITIONS", "none")
    sys.path.insert(0, str(REPO / "scripts"))
    from structure_write_guard import denial

    (tmp_path / "query.sql").write_text("CREATE TABLE run_record (batch_id TEXT);\n")
    event = {"hook_event_name": "PreToolUse", "tool_name": "Write", "cwd": str(tmp_path), "tool_input": {
        "file_path": "query.sql",
        "content": "CREATE TABLE run_record (batch_id TEXT);\n\nSELECT batch_id FROM run_record;\n",
    }}

    # When
    reason = denial(event)

    # Then
    assert reason is None
