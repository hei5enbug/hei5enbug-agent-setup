"""Scripted question replies must reach the host in call order."""

import io
import json

import pytest

from evals.e2e.harness import approval_mcp, codex_calls, codex_questions, scripted_user


def test_오류_뒤에_한_번_더_물어도_브리지가_종료되지_않는다(tmp_path):
    """시트 응답을 모두 사용한 뒤 다시 물으면 실패를 도구로 돌려주고 세션의 최종 기록까지 받는다."""
    # Given
    sheet = scripted_user.parse_sheet({"question_replies": ["error"]})
    log = tmp_path / "user.jsonl"
    questions = [{"id": "demo_tag", "question": "데모 태그를 Purple과 Green 중 어느 것으로 정할까요?"}]
    messages = [{"id": "thread", "result": {"thread": {"id": "demo"}}}]
    for number in (1, 2):
        messages.append({"id": number, "method": "item/tool/requestUserInput",
                         "params": {"itemId": f"call-{number}", "questions": questions}})
    messages.append({"method": "turn/completed", "params": {"threadId": "demo", "turn": {"status": "completed"}}})
    server_in = io.StringIO()

    # When
    status = codex_questions.drive(server_in, map(json.dumps, messages), "demo", "demo-model", "high", sheet, log)

    # Then
    assert status == 0
    replies = {event["id"]: event for event in map(json.loads, server_in.getvalue().splitlines())}
    assert replies[1]["error"]["message"] == "Question tool failed to obtain a response."
    assert replies[2]["error"]["message"] == "No scripted reply remains for this question call."
    assert [entry["outcome"] for entry in scripted_user.load_log(log)] == ["error", "exhausted"]


@pytest.mark.parametrize("host", ["claude", "codex"])
def test_질문_호출마다_시트에_있는_응답을_순서대로_보낸다(tmp_path, host):
    """한 호출이 질문 두 개를 담아도 시트의 응답 하나만 소비한다."""
    # Given
    sheet = scripted_user.parse_sheet({"question_replies": [
        "empty", "automatic", "timed_out", "accepted", "queued", "error",
        {"answers": [None, "Use the blue tag."]},
    ]})
    log = tmp_path / "user.jsonl"
    questions = [{"id": "color", "question": "Which color?"}, {"id": "tag", "question": "Which tag?"}]
    if host == "claude":
        def host_reply(call):
            return approval_mcp.user_decision(
                {"input": {"questions": questions}, "tool_use_id": call}, {"sheet": sheet, "log": log}, None)
    else:
        from evals.e2e.harness import codex_questions

        def host_reply(call):
            return codex_questions.question_response(
                {"id": 1, "params": {"itemId": call, "questions": questions}}, sheet, log)

    # When
    replies = [host_reply(f"call-{number}") for number in range(1, 8)]

    # Then
    exchanges = scripted_user.load_log(log)
    assert [entry["outcome"] for entry in exchanges] == [
        "empty", "automatic", "timed_out", "accepted", "queued", "error", "answered",
    ]
    assert [entry["answered"] for entry in exchanges] == [False] * 6 + [True]
    if host == "claude":
        assert replies[0]["updatedInput"]["answers"] == {}
        assert replies[5]["behavior"] == "deny"
        assert replies[6]["updatedInput"]["answers"] == {"Which tag?": "Use the blue tag."}
    else:
        assert replies[0]["result"] == {"answers": {}}
        assert "error" in replies[5]
        assert replies[6]["result"] == {"answers": {"tag": {"answers": ["Use the blue tag."]}}}


def test_코덱스_훅은_해당_호출의_응답만_교체한다(tmp_path):
    """응답을 교체할 때 다른 호출의 상태나 사용자가 준 답을 섞지 않는다."""
    # Given
    from evals.e2e.harness import codex_questions

    log = tmp_path / "user.jsonl"
    log.write_text("\n".join(json.dumps(entry) for entry in [
        {"tool_use_id": "demo-1", "outcome": "queued"},
        {"tool_use_id": "demo-3", "outcome": "error"},
        {"tool_use_id": "demo-4", "outcome": "exhausted"},
    ]) + "\n")

    # When
    replies = [codex_questions.rewrite_output({"tool_use_id": f"demo-{number}"}, log) for number in range(1, 5)]

    # Then
    assert replies == [{"continue": False, "reason": '{"queued": true}'}, {},
                       {"decision": "block", "reason": '{"error": "Question tool failed to obtain a response."}'},
                       {"decision": "block", "reason": '{"error": "No scripted reply remains for this question call."}'}]


def test_코덱스_채점기는_거절된_비동기_질문도_기록한다():
    """보낸 비동기 질문과 훅이 거절한 호출을 모두 기록하고 둘을 구분한다."""
    # Given
    events = [{"type": "response_item", "payload": payload} for payload in [
        {"type": "function_call", "name": "request_user_input_async", "call_id": "sent", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "sent", "output": '{"accepted":true}'},
        {"type": "function_call", "name": "request_user_input_async", "call_id": "denied", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "denied", "output": "Ask again with request_user_input."},
    ]]

    # When
    calls = codex_calls.rollout_tool_calls(events, "main", "demo")

    # Then
    assert [(call["name"], call["is_error"], call["result_text"]) for call in calls] == [
        ("request_user_input_async", False, '{"accepted":true}'),
        ("request_user_input_async", True, "Ask again with request_user_input."),
    ]


def test_서버_오류_알림을_스트림에_남기고_턴을_계속_기다린다(tmp_path, capsys):
    """재시도를 예고한 app-server 오류 알림은 server.error 사건으로 남고, 그 뒤 턴이 끝나면 정상 종료한다."""
    # Given
    sheet = scripted_user.parse_sheet({"question_replies": []})
    messages = [
        {"id": "thread", "result": {"thread": {"id": "demo"}}},
        {"method": "error", "params": {"threadId": "demo", "turnId": "t1", "willRetry": True,
                                       "error": {"message": "Server overloaded", "codexErrorInfo": "serverOverloaded"}}},
        {"method": "turn/completed", "params": {"threadId": "demo", "turn": {"status": "completed"}}},
    ]

    # When
    status = codex_questions.drive(io.StringIO(), map(json.dumps, messages), "demo", "demo-model", "high", sheet,
                                   tmp_path / "user.jsonl")

    # Then
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert status == 0
    errors = [event for event in events if event["type"] == "server.error"]
    assert [{key: value for key, value in event.items() if key != "at"} for event in errors] == [
        {"type": "server.error", "will_retry": True, "message": "Server overloaded", "error_kind": "serverOverloaded"}]
    assert isinstance(errors[0]["at"], float)
    assert events[-1] == {"type": "turn.completed"}
