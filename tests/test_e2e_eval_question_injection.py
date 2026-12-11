"""Scripted question replies must reach the host in call order."""

import json

import pytest

from evals.e2e.harness import approval_mcp, codex_calls, scripted_user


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
    ]) + "\n")

    # When
    replies = [codex_questions.rewrite_output({"tool_use_id": call}, log) for call in ["demo-1", "demo-2", "demo-3"]]

    # Then
    assert replies == [{"continue": False, "reason": '{"queued": true}'}, {},
                       {"decision": "block", "reason": '{"error": "Question tool failed to obtain a response."}'}]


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
