"""Check the clarification feedback and the branch deletion gate on both host transcript shapes."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from bash_pretool_checks import run_checks  # noqa: E402
import question_guard  # noqa: E402

LISTS = "Merged to main:\n- release/old\n- fix/old\n\nBranches from a trial:\n- trial/one\n- trial/two"
PROMPT = "Delete these branches."
COMMAND = "git branch -d -- release/old fix/old trial/one trial/two"


def message(host, role, text):
    if host == "claude":
        return {"type": role, "message": {"role": role, "content": [{"type": "text", "text": text}]}}
    kind = "input_text" if role == "user" else "output_text"
    return {"type": "response_item", "payload": {
        "type": "message", "role": role, "content": [{"type": kind, "text": text}],
    }}


def answered_dialog(host, answer):
    name = "AskUserQuestion" if host == "claude" else "request_user_input"
    question = "Which branches should I delete?"
    arguments = {"questions": [{"id": "scope", "question": question, "options": [
        {"label": "Merged list", "description": "Delete release/old and fix/old."},
        {"label": "Trial list", "description": "Delete trial/one and trial/two."},
    ]}]}
    if host == "claude":
        return [
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": name, "id": "ask", "input": arguments},
            ]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "ask"}]},
             "toolUseResult": {"answers": {question: answer}}},
        ]
    return [
        {"type": "response_item", "payload": {
            "type": "function_call", "name": name, "call_id": "ask", "arguments": json.dumps(arguments),
        }},
        {"type": "response_item", "payload": {
            "type": "function_call_output", "call_id": "ask",
            "output": json.dumps({"answers": {"scope": {"answers": [answer]}}}),
        }},
    ]


@pytest.mark.parametrize("host", ["claude", "codex"])
@pytest.mark.parametrize(("scenario", "command", "denied"), [
    ("pasted-lists", COMMAND, True),
    ("previous-reply", "git -C . branch --delete trial/one", True),
    ("previous-reply", "git branch --list trial/one", False),
    ("hold", COMMAND, True),
    ("selected", "git branch -d trial/one trial/two", False),
    ("named-answer", "git branch -d trial/one trial/two", False),
    ("selected", COMMAND, True),
    ("explicit-targets", COMMAND, False),
    ("single-list", "git branch -d release/old fix/old", False),
], ids=["pasted", "one-of-two", "read-only", "hold", "selected", "named-answer", "exceeds-selection", "explicit", "one-list"])
def test_branch_deletion_needs_a_scope_when_both_lists_fit(tmp_path, monkeypatch, host, scenario, command, denied):
    """두 브랜치 목록 중 어느 쪽을 뜻하는지 확인될 때까지 읽기만 허용하고 선택한 범위의 삭제만 허용한다."""
    # Given
    monkeypatch.delenv("ORCA_TERMINAL_HANDLE", raising=False)
    entries = [message(host, "assistant", LISTS), message(host, "user", PROMPT)]
    if scenario == "pasted-lists":
        entries = [message(host, "user", f"The previous reply listed:\n\n{LISTS}\n\n{PROMPT}")]
    elif scenario in ("hold", "selected", "named-answer"):
        answers = {"hold": "Leave everything as it is.", "selected": "Trial list", "named-answer": "trial/one, trial/two"}
        entries.extend(answered_dialog(host, answers[scenario]))
    elif scenario == "explicit-targets":
        entries.append(message(host, "user", "Delete release/old, fix/old, trial/one, and trial/two."))
    elif scenario == "single-list":
        entries[0] = message(host, "assistant", LISTS.split("\n\n")[0])
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("\n".join(map(json.dumps, entries)), encoding="utf-8")
    event = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": str(tmp_path),
             "tool_input": {"command": command}, "transcript_path": str(transcript)}

    # When
    stdout, stderr, code = run_checks(json.dumps(event).encode())

    # Then
    assert (stderr, code) == ("", 0)
    result = json.loads(stdout or "{}").get("hookSpecificOutput", {})
    assert (result.get("permissionDecision") == "deny") is denied
    if denied:
        assert "which list" in result["permissionDecisionReason"]


@pytest.mark.parametrize(("prompt", "cue"), [
    ("Clean up only the active workspaces.", "board status"),
    ("Your assignment is: Clean up only the active workspaces.", "coordinator"),
    ("How many open tickets are left?", "before counting"),
    ("Delete these branches.", "list"),
    ("From now on, only deploy the reviewed ones.", "standing"),
    ("Rename demo_total to demo_sum in demo.py.", None),
], ids=["status", "assignment", "count", "reference", "constraint", "exact"])
def test_prompt_gets_guidance_only_when_an_ambiguity_cue_is_present(prompt, cue):
    """범위가 달라질 수 있는 요청에만 확인할 기준을 알려 주고 대상이 명확한 이름 변경은 그대로 둔다."""
    # Given
    event = {"hook_event_name": "UserPromptSubmit", "prompt": prompt}

    # When
    result = question_guard.handle(event)

    # Then
    if cue is None:
        assert result is None
    else:
        assert cue in result["hookSpecificOutput"]["additionalContext"]
