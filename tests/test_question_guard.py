"""Exercise the registered question hook with both hosts' dialog inputs."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ("AskUserQuestion", "request_user_input")


def checklist_question(tool, label=None):
    question = {
        "question": "demo-tool 초안의 완료 체크리스트에서 겹치는 두 줄을 지울까요?",
        "header": "완료 체크리스트",
        "options": [
            {"label": "두 줄 삭제 (Recommended)", "description": "A와 B를 지웁니다."},
            {"label": "그대로 둠", "description": "A와 B를 남깁니다."},
        ],
    }
    if tool == "AskUserQuestion":
        question["multiSelect"] = False
        question["options"][0]["preview"] = "demo-tool 체크리스트\n  A  지움\n  B  지움"
    else:
        question["id"] = "checklist"
    if label is not None:
        question["options"].append({"label": label, "description": "여기에서 답을 고릅니다."})
    return question


def run_guard(tmp_path, tool, questions, event="PreToolUse"):
    payload = {"hook_event_name": event, "tool_name": tool, "tool_input": {"questions": questions}}
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts/question_guard.py")],
        input=json.dumps(payload, ensure_ascii=False), text=True, encoding="utf-8", capture_output=True, check=True,
        env={"PATH": os.defpath, "HOME": str(tmp_path), "XDG_STATE_HOME": str(tmp_path / "state")},
    ).stdout


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("label", ["직접 입력", "Other", "cUSTOM (Recommended)", "Type your own", "기타", "직접 작성"])
def test_자유_입력_선택지를_넣으면_호스트의_자유_입력_줄을_알려_주고_막는다(tmp_path, tool, label):
    """가상의 체크리스트 질문에 직접 입력 선택지를 더하면 대화상자를 열기 전에 막는다."""
    # Given
    questions = [checklist_question(tool, label)]

    # When
    output = json.loads(run_guard(tmp_path, tool, questions))["hookSpecificOutput"]

    # Then
    assert output["hookEventName"] == "PreToolUse"
    assert output["permissionDecision"] == "deny"
    assert "host already adds its own free-form row" in output["permissionDecisionReason"]
    assert "Remove that option" in output["permissionDecisionReason"]


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("label", [None, "Other files", "Custom export (Recommended)"])
def test_질문에_직접_입력_선택지가_없으면_통과한다(tmp_path, tool, label):
    """체크리스트 질문에서 직접 입력 선택지만 빼거나 실제 선택지로 바꾸면 통과한다."""
    # Given
    questions = [checklist_question(tool, label)]

    # When
    output = run_guard(tmp_path, tool, questions)

    # Then
    assert output == ""


def test_두_번째_질문에_직접_입력_선택지가_있어도_막는다(tmp_path):
    """두 번째 질문에만 직접 입력 선택지가 있어도 전체 호출을 막는다."""
    # Given
    tool = "AskUserQuestion"
    questions = [checklist_question(tool), checklist_question(tool, "Other")]

    # When
    output = json.loads(run_guard(tmp_path, tool, questions))["hookSpecificOutput"]

    # Then
    assert output["permissionDecision"] == "deny"


@pytest.mark.parametrize(
    ("tool", "event", "questions"),
    [("Bash", "PreToolUse", [checklist_question("AskUserQuestion", "Other")]),
     ("AskUserQuestion", "PostToolUse", [checklist_question("AskUserQuestion", "Other")]),
     ("AskUserQuestion", "PreToolUse", [None, {"options": [None, {"label": 5}]}]),
     ("AskUserQuestion", "PreToolUse", "Other"),
     ([], "PreToolUse", [checklist_question("AskUserQuestion", "Other")])],
)
def test_대상이_아닌_이벤트와_형식이_다른_입력에는_아무것도_출력하지_않는다(tmp_path, tool, event, questions):
    """질문 전 호출이 아니거나 입력 형식이 다르면 아무것도 출력하지 않는다."""
    # Given
    event_name = event

    # When
    output = run_guard(tmp_path, tool, questions, event_name)

    # Then
    assert output == ""


def test_공용_PreToolUse에_두_질문_도구를_대상으로_훅이_한_번_등록된다():
    """공용 훅이 두 질문 도구를 질문창을 열기 전에 각각 한 번 검사한다."""
    # Given
    hooks = json.loads((ROOT / "hooks/hooks.json").read_text(encoding="utf-8"))["hooks"]

    # When
    registrations = [(event, group["matcher"], hook) for event, groups in hooks.items() for group in groups
                     for hook in group["hooks"] if hook["command"].endswith(" question_guard.py")]

    # Then
    assert len(registrations) == 1
    event, matcher, hook = registrations[0]
    assert event == "PreToolUse"
    assert all(re.search(matcher, tool) for tool in TOOLS)
    assert not re.search(matcher, "Bash")
    assert hook["command"] == 'sh "${CLAUDE_PLUGIN_ROOT}/scripts/hook_python.sh" question_guard.py'
    assert hook["timeout"] == 5
