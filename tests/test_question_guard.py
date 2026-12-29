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


def test_공용_PreToolUse에_세_질문_도구를_대상으로_훅이_한_번_등록된다():
    """공용 훅은 두 호스트의 동기 질문과 Codex의 비동기 질문을 각각 한 번 검사한다."""
    # Given
    hooks = json.loads((ROOT / "hooks/hooks.json").read_text(encoding="utf-8"))["hooks"]

    # When
    registrations = [(group["matcher"], hook) for group in hooks["PreToolUse"] for hook in group["hooks"]
                     if hook["command"].endswith(" question_guard.py")]

    # Then
    assert len(registrations) == 1
    matcher, hook = registrations[0]
    assert all(re.search(matcher, tool) for tool in (*TOOLS, "request_user_input_async"))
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
                                     "previous turn", "fullwidth", "two results for one call", "two unanswered"])
def test_최상위_세션이_질문으로_끝나면_질문_도구를_안내한다(tmp_path, tool, context):
    """앞서 몇 번 물었는지와 관계없이 이번 턴의 마지막 질문은 질문 도구로 다시 묻게 한다."""
    # Given
    missed = dialog(tool, 1)
    contexts = {
        "another hook": [feedback(tool, "Rewrite in Korean.")],
        "answered": [*dialog(tool, 1, "Keep both"), *dialog(tool, 2, "Apply the fix")],
        "one unanswered": missed,
        "previous turn": [*missed, *dialog(tool, 2), prompt(tool)],
        "two results for one call": [*missed, missed[-1]],
        "two unanswered": [*missed, *dialog(tool, 2, " ")],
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
@pytest.mark.parametrize("context", ["code", "quote", "subagent", "assigned", "parent", "statement in subagent",
                                     "statement in assigned"])
def test_질문_복구가_필요_없는_멈춤은_통과한다(tmp_path, tool, context):
    """코드나 인용 안의 질문과 위임받은 세션의 질문은 위치와 관계없이 턴을 끝낸다."""
    # Given
    entries = [prompt(tool)]
    text = {
        "code": f"Example\n```text\n{FINAL_QUESTION}\n```",
        "quote": f"Example\n> {FINAL_QUESTION}",
    }.get(context, f"{FINAL_QUESTION} The fix is ready." if context.startswith("statement") else FINAL_QUESTION)
    context = context.removeprefix("statement in ")
    role_env = {"assigned": {"HEI5ENBUG_ASSIGNED_ROLE": "worker"},
                "parent": {"HEI5ENBUG_PARENT_SESSION": "parent-session"}}.get(context)

    # When
    output = stop(tmp_path, tool, entries, text, role_env=role_env,
                  agent_id="agent-1" if context == "subagent" else None)

    # Then
    assert output == ""


ASKING_REPLIES = (
    "Item | Text\n--- | ---\nTitle | demo-a\n\nDelete demo-a?",
    "Done. Delete demo-a?",
    "Delete demo-a? (Recommended: delete.)",
    "Which one?\n\n1. `demo-a`\n2. `demo-b`\n3. Stop",
    "Delete demo-a?\n\nThe tests passed.",
    f"{FINAL_QUESTION} The fix is ready.",
    "Tell me which key to use.",
    "Please confirm whether demo-a can go.",
    "어떤 키를 쓸지 알려 주세요.",
    "demo-a를 지울지 정해 주세요.",
    "둘 중 하나를 골라 주십시오. 테스트는 통과했습니다.",
)
SETTLED_REPLIES = (
    'The dialog shows "Delete demo-a?" now.',
    "The dialog shows “Delete demo-a?” now.",
    "대화창에 「demo-a를 지울까요?」가 보입니다.",
    "The label is `Delete demo-a?` now.",
    "Example\n```text\nDelete demo-a?\n```\nDone.",
    "Example\n> Delete demo-a?\n\nDone.",
    "| Item | Text |\n|---|---|\n| Title | Delete demo-a? |",
    "Item | Text\n--- | ---\nTitle | Delete demo-a?\n\nDone.",
    "See [Delete demo-a?](https://example.com/a) for the text.",
    'The note says "Tell me which key to use." already.',
    "The page is https://example.com/a?b=1 now.",
    "Let me know if you need more.",
    "문제가 생기면 알려 주세요.",
    "환경 변수를 설정해 주세요.",
    "Deleted demo-a.",
)


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("text", ASKING_REPLIES)
def test_답변_어디에_있든_질문이나_결정_요청이면_질문_도구를_안내한다(tmp_path, tool, text):
    """질문 뒤에 다른 문장이 있거나 물음표 없이 결정을 요청해도 질문 도구로 묻게 한다."""
    # Given
    entries = [prompt(tool)]

    # When
    reason = stop_reason(tool, stop(tmp_path, tool, entries, text))

    # Then
    assert f"`{tool}`" in reason
    assert "ended with" not in reason
    assert all(part in reason for part in ("optional", "not for the user", "code block or block quote"))


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("text", SETTLED_REPLIES)
def test_인용한_질문과_열린_제안과_서술문은_통과한다(tmp_path, tool, text):
    """따옴표, 코드, 표, 링크, 주소 안의 물음표와 결정을 요청하지 않는 문장에는 안내하지 않는다."""
    # Given
    entries = [prompt(tool)]

    # When
    output = stop(tmp_path, tool, entries, text)

    # Then
    assert output == ""


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("feedback_source", ["current turn", "previous turn", "user quote"])
def test_멈춤_훅이_이미_안내한_턴에서도_다시_질문_도구를_안내한다(tmp_path, tool, feedback_source):
    """이번 턴에 훅이 이미 안내했거나 이전 안내를 인용해도 질문 도구로 다시 묻게 한다."""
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
    assert stop_reason(tool, output) == reason


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("text", [FINAL_QUESTION, f"{FINAL_QUESTION} The fix is ready."])
@pytest.mark.parametrize("later_empty", [False, True])
def test_질문_도구의_마지막_결과가_오류일_때만_본문_질문으로_끝낸다(tmp_path, tool, later_empty, text):
    """같은 턴에 이미 오류가 나도 그 뒤 질문 도구가 빈 답을 주면 다시 도구로 묻게 한다."""
    # Given
    attempt, result = dialog(tool, 1)
    if tool == "AskUserQuestion":
        result["message"]["content"][0].update(is_error=True, content="Question tool failed to obtain a response.")
    else:
        result["payload"]["output"] = '{"error": "Question tool failed to obtain a response."}'
    entries = [prompt(tool), attempt, result, *(dialog(tool, 2) if later_empty else [])]

    # When
    output = stop(tmp_path, tool, entries, text)

    # Then
    if later_empty:
        assert tool in stop_reason(tool, output)
    else:
        assert output == ""


@pytest.mark.parametrize("previous", ["empty", "automatic", "timed out", "queued", "accepted", "answered", "another turn", "none"])
def test_이번_턴의_마지막_질문에_답이_없으면_비동기_질문을_막는다(tmp_path, previous):
    """빈 답이나 상태를 마지막으로 받았을 때만 비동기 호출을 막고 다른 호출에는 안내를 보낸다."""
    # Given
    tool = "request_user_input"
    missing = {
        "empty": '{"answers":{}}', "automatic": '{"automatic":true,"answers":{"demo":{"answers":["Purple"]}}}',
        "timed out": '{"timed_out":true}', "queued": '{"queued":true}', "accepted": '{"accepted":true}',
    }
    entries = [prompt(tool)]
    if previous != "none":
        entries.extend(dialog(tool, 1))
        entries[-1]["payload"]["output"] = missing.get(previous, missing["empty"])
    if previous == "answered":
        entries.extend(dialog(tool, 2, "Purple"))
    if previous == "another turn":
        entries.append(prompt(tool))
    path = tmp_path / "session.jsonl"
    path.write_text("\n".join(map(json.dumps, entries)) + "\n", encoding="utf-8")

    # When
    raw = run_event(tmp_path, {"hook_event_name": "PreToolUse", "tool_name": "request_user_input_async",
                               "transcript_path": str(path)}, env={"PLUGIN_ROOT": str(ROOT)})

    # Then
    assert raw
    output = json.loads(raw)["hookSpecificOutput"]
    if previous in missing:
        assert output["permissionDecision"] == "deny"
        assert "`request_user_input`" in output["permissionDecisionReason"]
    else:
        assert output.get("permissionDecision") != "deny"
        assert "`request_user_input`" in output["additionalContext"]
        assert "only sends" in output["additionalContext"]


@pytest.mark.parametrize("verified", [True, False])
def test_exec_질문에_실제로_답을_받으면_앞선_미응답을_대체한다(tmp_path, verified):
    """Codex가 확인한 답이 들어오면 앞선 미응답 때문에 비동기 질문이 차단되지 않는다."""
    # Given
    tool = "request_user_input"
    attempt, result = dialog(tool, 1)
    result["payload"]["output"] = '{"answers":{}}'
    retry = codex_item("custom_tool_call", name="exec", call_id="call_demo",
                       input="text(await tools.message_user__request_user_input(question));")
    receipt = {"type": "retained_context", "payload": {
        "type": "verified_answer", "turn_id": "demo-turn", "call_id": "exec-demo",
        "questions": [{"question": "Which demo tag?", "answer": "Purple"}], "acceptance_order": 2,
    }}
    wrapped_result = codex_item("custom_tool_call_output", call_id="call_demo", output=[
        {"type": "input_text", "text": "Script completed\nOutput:\n"},
        {"type": "input_text", "text": '{"answers":{"demo":{"answers":["Purple"]}}}'},
    ])
    entries = [prompt(tool), attempt, result, retry, *([receipt] if verified else []), wrapped_result]
    path = tmp_path / "session.jsonl"
    path.write_text("\n".join(map(json.dumps, entries)) + "\n", encoding="utf-8")
    payload = {"hook_event_name": "PreToolUse", "tool_name": "request_user_input_async", "transcript_path": str(path)}

    # When
    response = json.loads(run_event(tmp_path, payload, env={"PLUGIN_ROOT": str(ROOT)}))

    # Then
    output = response["hookSpecificOutput"]
    if verified:
        assert "only sends" in output["additionalContext"]
    else:
        assert output["permissionDecision"] == "deny"


def wrapped_dialog(number, result='{"answers":{}}', ids=("cleanup_scope",)):
    """A Codex code-mode cell that calls the blocking question, reports a running cell, and a wait that returns."""
    questions = ",".join(f'{{header:"Scope",id:"{item}",question:"Remove demo-a?",options:[]}}' for item in ids)
    call, wait = f"call_exec_{number}", f"call_wait_{number}"
    return [
        codex_item("custom_tool_call", name="exec", call_id=call,
                   input=f"text(await tools.message_user__request_user_input({{questions:[{questions}]}}));"),
        codex_item("custom_tool_call_output", call_id=call, output=f"Script running with cell ID {number}\nWall time 31.0 seconds\nOutput:\n"),
        codex_item("function_call", name="wait", call_id=wait, arguments=json.dumps({"cell_id": str(number), "yield_time_ms": 1000})),
        codex_item("function_call_output", call_id=wait, output=[
            {"type": "input_text", "text": "Script completed\nWall time 0.0 seconds\nOutput:\n"},
            {"type": "input_text", "text": result},
        ]),
    ]


def verified_receipt(number):
    return {"type": "retained_context", "payload": {
        "type": "verified_answer", "turn_id": "demo-turn", "call_id": f"exec-demo-{number}",
        "questions": [{"question": "Remove demo-a?", "answer": "Keep it"}], "acceptance_order": 1,
    }}


def test_감싼_질문이_빈_답을_세_번_돌려주면_서술문으로도_턴을_끝내지_못하고_확인된_답에서야_끝난다(tmp_path):
    """exec로 감싼 차단 질문이 매번 빈 답을 돌려주면 서술문 최종 답도 막아 같은 도구로 다시 묻게 하고, 비동기 질문도 막는다.
    네 번째 호출에 확인된 답이 들어오면 그때 턴을 끝낼 수 있다."""
    tool = "request_user_input"
    entries = [prompt(tool)]
    for attempt in range(1, 4):
        # Given
        entries += wrapped_dialog(attempt)
        path = tmp_path / "session.jsonl"
        path.write_text("\n".join(map(json.dumps, entries)) + "\n", encoding="utf-8")

        # When
        output = stop(tmp_path, tool, entries, "Select an option in the dialog to continue.")
        pre = json.loads(run_event(tmp_path, {"hook_event_name": "PreToolUse", "tool_name": "request_user_input_async",
                                               "transcript_path": str(path)}, env={"PLUGIN_ROOT": str(ROOT)}))

        # Then
        reason = stop_reason(tool, output)
        assert "`request_user_input`" in reason and "`cleanup_scope`" in reason
        assert pre["hookSpecificOutput"]["permissionDecision"] == "deny"
        entries.append(feedback(tool, reason))

    # Given
    answered = wrapped_dialog(4, '{"answers":{"cleanup_scope":{"answers":["Keep it"]}}}')
    entries += [*answered[:2], verified_receipt(4), *answered[2:]]

    # When
    output = stop(tmp_path, tool, entries, "Kept demo-a and removed the rest.")

    # Then
    assert output == ""


def test_직접_질문의_두_답_중_하나만_오면_빠진_질문만_다시_묻고_채팅_답이_오면_끝난다(tmp_path):
    """두 질문 중 하나만 답을 받으면 빠진 질문 id만 다시 묻게 하고, 사용자가 채팅으로 답한 다음 턴은 막지 않는다."""
    # Given
    tool = "request_user_input"
    questions = [{**checklist_question(tool), "id": "demo_scope"}, {**checklist_question(tool), "id": "demo_backup"}]
    output = json.dumps({"answers": {"demo_scope": {"answers": ["Keep both"]}, "demo_backup": {"answers": []}}})
    call = [codex_item("function_call", call_id="call-1", name=tool, arguments=json.dumps({"questions": questions})),
            codex_item("function_call_output", call_id="call-1", output=output)]
    chat = codex_item("message", role="user", content=[{"type": "input_text", "text": "Back it up first."}])

    # When
    partial = stop(tmp_path, tool, [prompt(tool), *call], "I will wait for the backup choice.")
    settled = stop(tmp_path, tool, [prompt(tool), *call, chat], "Backed up demo-a and removed it.")

    # Then
    reason = stop_reason(tool, partial)
    assert "`demo_backup`" in reason and "`demo_scope`" not in reason and "only those questions" in reason
    assert settled == ""


@pytest.mark.parametrize("case", ["cancelled", "wrapped error", "still running"])
def test_취소나_감싼_호출의_실제_오류는_대기를_끝내고_오류는_본문_질문을_허용한다(tmp_path, case):
    """사용자가 취소한 다음 턴, 감싼 호출의 실제 오류, 아직 실행 중인 셀은 턴 종료를 막지 않는다."""
    # Given
    tool = "request_user_input"
    entries = [prompt(tool), *wrapped_dialog(1)]
    text = "Stopped without removing anything."
    if case == "cancelled":
        entries.append(codex_item("message", role="user", content=[{"type": "input_text", "text": "Cancel this task."}]))
    if case == "wrapped error":
        entries[-1]["payload"]["output"] = [{"type": "input_text", "text": "Script error:\nrequest_user_input failed: closed"}]
        text = FINAL_QUESTION
    if case == "still running":
        entries = entries[:2]

    # When
    output = stop(tmp_path, tool, entries, text)

    # Then
    assert output == ""


def test_네임스페이스가_붙은_질문_도구도_같은_훅으로_검사한다():
    """Codex 코드 모드의 message_user__ 접두사 질문 도구도 질문 훅 matcher에 걸린다."""
    # Given
    hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    matcher = next(entry["matcher"] for entry in hooks if "question_guard.py" in json.dumps(entry))

    # When
    matched = [tool for tool in ("message_user__request_user_input", "message_user__request_user_input_async")
               if re.search(matcher, tool)]

    # Then
    assert len(matched) == 2


def test_감싼_호출의_두_질문_중_하나만_확인된_답이면_남은_질문을_다시_묻는다(tmp_path):
    """확인된 답 기록이 두 질문 중 하나만 담으면 답한 질문은 빼고 남은 질문 id만 다시 묻게 한다.
    기록된 질문 글 뒤에 고른 선택지가 붙어 있어도 답한 것으로 센다."""
    # Given
    tool = "request_user_input"
    call = codex_item("custom_tool_call", name="exec", call_id="call_exec_1", input=(
        'text(await tools.message_user__request_user_input({questions:['
        '{header:"Scope",id:"demo_scope",question:"Remove demo-a?",options:[]},'
        '{header:"Backup",id:"demo_backup",question:"Keep a backup of demo-a?",options:[]}]}));'))
    receipt = {"type": "retained_context", "payload": {
        "type": "verified_answer", "turn_id": "demo-turn", "call_id": "exec-demo-1",
        "questions": [{"question": "Remove demo-a? Remove (Recommended): drop the folder", "answer": "Remove"}],
    }}

    # When
    output = stop(tmp_path, tool, [prompt(tool), call, receipt], "Removed demo-a.")

    # Then
    reason = stop_reason(tool, output)
    assert "`demo_backup`" in reason and "`demo_scope`" not in reason


def test_작업_도중_사용자가_취소를_보내면_미응답_질문의_대기가_끝난다(tmp_path):
    """같은 작업 안에서 미응답 질문 뒤에 사용자 메시지가 오면 대기를 끝내고 서술문 답으로 턴을 끝낼 수 있다."""
    # Given
    tool = "request_user_input"
    started = {"type": "event_msg", "payload": {"type": "task_started"}}
    cancel = codex_item("message", role="user", content=[{"type": "input_text", "text": "Cancel this task."}])
    entries = [started, *wrapped_dialog(1), cancel]

    # When
    output = stop(tmp_path, tool, entries, "Stopped without removing anything.")

    # Then
    assert output == ""


@pytest.mark.parametrize(("questions", "recorded", "pending"), [
    pytest.param('{header:"Scope",id:"demo_scope",question:"Remove demo-a?",options:[{label:"Remove",description:"Drop it"}]},'
                 '{header:"Backup",id:"demo_backup",question:"Keep a backup?",options:[{label:"Keep",description:"Save it"}]}',
                 ["Remove demo-a? Remove: Drop it"], "demo_backup", id="선택지 객체가 있는 두 질문 중 하나만 답함"),
    pytest.param('{"id":"demo_a","question":"Remove it?","options":[]},{"id":"demo_b","question":"Remove it?","options":[]}',
                 ["Remove it? Yes"], "demo_a|demo_b", id="따옴표 키와 같은 문구의 두 질문에 답 하나"),
    pytest.param('{id:"demo_short",question:"Remove it?",options:[]},{id:"demo_long",question:"Remove it? Also the branch",options:[]}',
                 ["Remove it? Also the branch Yes"], "demo_short", id="한 질문이 다른 질문의 앞부분"),
])
def test_확인된_답_하나는_감싼_질문_하나만_채운다(tmp_path, questions, recorded, pending):
    """선택지 객체나 따옴표 키가 있어도 질문 객체를 읽고, 확인된 답 하나는 가장 길게 맞는 질문 하나만 채운다."""
    # Given
    tool = "request_user_input"
    call = codex_item("custom_tool_call", name="exec", call_id="call_exec_1",
                      input=f"text(await tools.message_user__request_user_input({{questions:[{questions}]}}));")
    receipt = {"type": "retained_context", "payload": {
        "type": "verified_answer", "turn_id": "demo-turn", "call_id": "exec-demo-1",
        "questions": [{"question": text, "answer": "Yes"} for text in recorded],
    }}

    # When
    output = stop(tmp_path, tool, [prompt(tool), call, receipt], "Done with demo-a.")

    # Then
    reason = stop_reason(tool, output)
    assert any(f"`{item}`" in reason for item in pending.split("|"))
