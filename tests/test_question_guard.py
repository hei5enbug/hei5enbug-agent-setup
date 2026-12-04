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
FINAL_QUESTION = "Shall I apply the fix to demo-a?"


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
    return run_event(tmp_path, payload)


def run_event(tmp_path, payload, env=None):
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts/question_guard.py")],
        input=json.dumps(payload, ensure_ascii=False), text=True, encoding="utf-8", capture_output=True, check=True,
        env={"PATH": os.defpath, "HOME": str(tmp_path), "XDG_STATE_HOME": str(tmp_path / "state"), **(env or {})},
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
    registrations = [(group["matcher"], hook) for group in hooks["PreToolUse"] for hook in group["hooks"]
                     if hook["command"].endswith(" question_guard.py")]

    # Then
    assert len(registrations) == 1
    matcher, hook = registrations[0]
    assert all(re.search(matcher, tool) for tool in TOOLS)
    assert not re.search(matcher, "Bash")
    assert hook["command"] == 'sh "${CLAUDE_PLUGIN_ROOT}/scripts/hook_python.sh" question_guard.py'
    assert hook["timeout"] == 5


def claude_message(role, content, **fields):
    return {"type": role, "message": {"role": role, "content": content}, **fields}


def codex_item(kind, **fields):
    return {"type": "response_item", "payload": {"type": kind, **fields}}


def prompt(tool):
    text = "Fix the parser in demo-a."
    if tool == "AskUserQuestion":
        return claude_message("user", text)
    return codex_item("message", role="user", content=[{"type": "input_text", "text": text}])


def dialog(tool, number, answer=None):
    call_id = f"call-{number}"
    question = checklist_question(tool)
    if tool == "AskUserQuestion":
        answers = {question["question"]: answer} if answer else {}
        result = {"type": "tool_result", "tool_use_id": call_id,
                  "content": "User has answered your questions." if answer else "The user skipped the question."}
        return [claude_message("assistant", [{"type": "tool_use", "name": tool, "id": call_id,
                                             "input": {"questions": [question]}}]),
                claude_message("user", [result], toolUseResult={"questions": [question], "answers": answers})]
    answers = {question["id"]: {"answers": [answer] if answer is not None else []}}
    return [codex_item("function_call", call_id=call_id, name=tool, arguments=json.dumps({"questions": [question]})),
            codex_item("function_call_output", call_id=call_id, output=json.dumps({"answers": answers}))]


def feedback(tool, reason):
    if tool == "AskUserQuestion":
        return {"type": "attachment", "attachment": {"type": "hook_additional_context", "content": [reason],
                                                        "hookName": "Stop", "hookEvent": "Stop"}}
    return codex_item("message", role="user", content=[{"type": "input_text", "text":
                      f'<hook_prompt hook_run_id="stop:17:/tmp/work/hooks.json">{reason}</hook_prompt>'}])


def final_message(tool, text):
    if tool == "AskUserQuestion":
        return claude_message("assistant", [{"type": "text", "text": text}])
    return codex_item("message", role="assistant", phase="final_answer", content=[{"type": "output_text", "text": text}])


def stop(tmp_path, tool, entries, text=FINAL_QUESTION, *, transcript_only=False, role_env=None, **fields):
    log = tmp_path / "session.jsonl"
    log.write_text("\n".join(map(json.dumps, [*entries, final_message(tool, text)])) + "\n", encoding="utf-8")
    event = {"hook_event_name": "Stop", "transcript_path": str(log), **fields}
    if not transcript_only:
        event["last_assistant_message"] = text
    env = {"PLUGIN_ROOT": str(ROOT)} if tool == "request_user_input" else {}
    return run_event(tmp_path, event, {**env, **(role_env or {})})


def stop_reason(tool, output):
    assert output, "the question should have continued the turn"
    result = json.loads(output)
    if tool == "AskUserQuestion":
        assert result["hookSpecificOutput"]["hookEventName"] == "Stop"
        return result["hookSpecificOutput"]["additionalContext"]
    assert result["decision"] == "block"
    return result["reason"]


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("context", ["fresh", "another hook", "answered", "one unanswered", "transcript only",
                                     "previous turn", "fullwidth", "two results for one call"])
def test_최상위_세션이_질문으로_끝나면_질문_도구를_안내한다(tmp_path, tool, context):
    """이 턴에서 두 번 묻지 않았다면 앞선 답변이나 다른 훅의 피드백이 있어도 질문 도구를 안내한다."""
    # Given
    missed = dialog(tool, 1)
    contexts = {
        "another hook": [feedback(tool, "Rewrite in Korean.")],
        "answered": [*dialog(tool, 1, "Keep both"), *dialog(tool, 2, "Apply the fix")],
        "one unanswered": missed,
        "previous turn": [*missed, *dialog(tool, 2), prompt(tool)],
        "two results for one call": [*missed, missed[-1]],
    }
    text = FINAL_QUESTION if context != "fullwidth" else "수정안을 적용할까요？"

    # When
    output = stop(tmp_path, tool, [prompt(tool), *contexts.get(context, [])], text,
                  transcript_only=context == "transcript only", stop_hook_active=context == "another hook")

    # Then
    reason = stop_reason(tool, output)
    assert tool in reason
    assert "continue if the conversation already settles the decision" in reason.casefold()


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("context", ["two unanswered", "code", "quote", "statement", "subagent", "assigned", "parent"])
def test_질문_복구가_필요_없는_멈춤은_통과한다(tmp_path, tool, context):
    """답 없이 두 번 물었거나 최상위 세션의 마지막 문장이 질문이 아니면 턴을 끝낸다."""
    # Given
    entries = [prompt(tool)]
    if context == "two unanswered":
        entries += [*dialog(tool, 1), *dialog(tool, 2, " ")]
    text = {
        "code": f"Example\n```text\n{FINAL_QUESTION}\n```",
        "quote": f"Example\n> {FINAL_QUESTION}",
        "statement": f"{FINAL_QUESTION} The fix is ready.",
    }.get(context, FINAL_QUESTION)
    role_env = {"assigned": {"HEI5ENBUG_ASSIGNED_ROLE": "worker"},
                "parent": {"HEI5ENBUG_PARENT_SESSION": "parent-session"}}.get(context)

    # When
    output = stop(tmp_path, tool, entries, text, role_env=role_env,
                  agent_id="agent-1" if context == "subagent" else None)

    # Then
    assert output == ""


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("feedback_source", ["current turn", "previous turn", "user quote"])
def test_이번_턴에서_보낸_훅_피드백만_한_번_제한에_센다(tmp_path, tool, feedback_source):
    """이번 턴에 이미 보낸 훅 피드백만 재실행을 막고, 이전 턴이나 사용자가 인용한 문구는 무시한다."""
    # Given
    reason = stop_reason(tool, stop(tmp_path, tool, [prompt(tool)]))
    entries = [prompt(tool), feedback(tool, reason)]
    if feedback_source == "previous turn":
        entries.append(prompt(tool))
    if feedback_source == "user quote":
        entries = [claude_message("user", reason) if tool == "AskUserQuestion" else
                   codex_item("message", role="user", content=[{"type": "input_text", "text": reason}])]

    # When
    output = stop(tmp_path, tool, entries, stop_hook_active=feedback_source == "current turn")

    # Then
    if feedback_source == "current turn":
        assert output == ""
    else:
        assert stop_reason(tool, output) == reason
