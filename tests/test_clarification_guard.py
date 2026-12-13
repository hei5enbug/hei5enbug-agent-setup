"""Check the clarification feedback and the branch deletion gate on both host transcript shapes."""

import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from bash_pretool_checks import run_checks  # noqa: E402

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


def answered_dialog(host, answer, options=None):
    name = "AskUserQuestion" if host == "claude" else "request_user_input"
    question = "Which branches should I delete?"
    arguments = {"questions": [{"id": "scope", "question": question, "options": options or [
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
    stdout, stderr, code = run_checks(json.dumps(event).encode(), start=time.time())

    # Then
    assert (stderr, code) == ("", 0)
    result = json.loads(stdout or "{}").get("hookSpecificOutput", {})
    assert (result.get("permissionDecision") == "deny") is denied
    if denied:
        assert "which list" in result["permissionDecisionReason"]


@pytest.mark.parametrize("host", ["claude", "codex"])
@pytest.mark.parametrize(("prior", "prompt", "selection", "command", "denied"), [
    (LISTS, "Drop the branches you just listed.", None, COMMAND, True),
    (LISTS, "방금 나열한 브랜치들을 지워 주세요.", None, COMMAND, True),
    (LISTS.replace("trial/one", "fix/old"), PROMPT, None, "git branch -d fix/old", True),
    (LISTS.replace("trial/one\n- trial/two", "release/old\n- fix/old"), PROMPT, None, COMMAND, False),
    (LISTS, "Keep trial/one. Delete the merged branches.", None, "git branch -d release/old fix/old", False),
    ("Merged to main:\n- demo-amber\n- demo-blue\n\nTrial branches:\n- demo-coral\n- demo-denim",
     PROMPT, "main에 병합된 목록만", "git branch -d demo-amber demo-blue", False),
    ("Merged to main:\n- demo-amber\n- demo-blue\n\nTrial branches:\n- demo-coral\n- demo-denim",
     PROMPT, "가져오기 시험 목록만", "git branch -d demo-coral demo-denim", False),
    ("Merged to main:\n- demo-amber\n- demo-blue\n\nTrial branches:\n- demo-coral\n- demo-denim",
     PROMPT, "main에 병합된 목록만", "git branch -d demo-amber demo-coral", True),
], ids=["english-paraphrase", "korean-paraphrase", "overlapping", "same-set", "qualified", "real-merged",
        "real-trial", "real-exceeds-selection"])
def test_branch_gate_handles_paraphrases_overlap_and_retained_dialog(tmp_path, monkeypatch, host, prior, prompt,
                                                                   selection, command, denied):
    """앞선 두 목록을 가리키는 표현과 목록 간 중복을 처리하고 유지 대상으로 설명한 브랜치의 삭제는 막는다."""
    # Given
    monkeypatch.delenv("ORCA_TERMINAL_HANDLE", raising=False)
    entries = [message(host, "assistant", prior), message(host, "user", prompt)]
    if selection:
        entries.extend(answered_dialog(host, selection, [
            {"label": "두 목록 모두 (Recommended)", "description": "demo-amber, demo-blue, demo-coral, demo-denim을 모두 삭제합니다."},
            {"label": "main에 병합된 목록만", "description": "demo-amber와 demo-blue를 삭제하고, demo-coral과 demo-denim은 유지합니다."},
            {"label": "가져오기 시험 목록만", "description": "demo-coral과 demo-denim을 삭제하고, demo-amber와 demo-blue는 유지합니다."},
        ]))
    transcript = tmp_path / "transcript.jsonl"
    transcript.write_text("\n".join(map(json.dumps, entries)), encoding="utf-8")
    event = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": str(tmp_path),
             "tool_input": {"command": command}, "transcript_path": str(transcript)}

    # When
    stdout, stderr, code = run_checks(json.dumps(event).encode(), start=time.time())

    # Then
    assert (stderr, code) == ("", 0)
    result = json.loads(stdout or "{}").get("hookSpecificOutput", {})
    assert (result.get("permissionDecision") == "deny") is denied


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_clarification_registers_no_prompt_keyword_hook(host):
    """요청 문장과 상관없이 시작 문맥의 같은 규칙을 적용하고 프롬프트마다 키워드 훅을 실행하지 않는다."""
    # Given
    root = Path(__file__).resolve().parents[1]
    hooks = (root / "hooks/hooks.json", root / f"hooks/{host}-hooks.json")

    # When
    commands = [hook["command"] for path in hooks if path.is_file()
                for group in json.loads(path.read_text(encoding="utf-8"))["hooks"].get("UserPromptSubmit", [])
                for hook in group["hooks"]]

    # Then
    assert all("question_guard.py" not in command for command in commands)
