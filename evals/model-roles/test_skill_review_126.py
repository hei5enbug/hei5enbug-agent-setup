"""고정 리뷰 패킷의 답변과 호스트 기록을 검증한다."""

import json

import pytest

import mr_cases
import mr_cli
import mr_grading


PACKETS = mr_cases.ROOT / "comparison_cases" / "p126"

GRADING = {
    "expectations": [
        {"text": "The output identifies job DEMO-17.", "passed": True, "evidence": "It says 'Job: DEMO-17'."},
        {"text": "The output reports that the job is ready.", "passed": False, "evidence": "It says 'Status: queued'."},
        {"text": "The output lists exactly three items.", "passed": True, "evidence": "It says 'Items: 3'."},
    ],
    "summary": {"passed": 2, "failed": 1, "total": 3, "pass_rate": 0.67},
}

COMPARISON = {
    "winner": "A",
    "reasoning": "Output B starts with the header `sku,count`. The task calls for headerless CSV.",
    "rubric": {
        side: {
            "content": {"correctness": 5, "completeness": 5, "accuracy": 5},
            "structure": {"organization": 5, "formatting": formatting, "usability": formatting},
            "content_score": 5,
            "structure_score": (5 + 2 * formatting) / 3,
            "overall_score": 5 + (5 + 2 * formatting) / 3,
        }
        for side, formatting in (("A", 5), ("B", 2))
    },
    "output_quality": {
        "A": {"score": 10, "strengths": ["Data rows only."], "weaknesses": []},
        "B": {"score": 8, "strengths": ["Correct stock counts."], "weaknesses": ["Extra header."]},
    },
}

LENS = {
    "status": "answered",
    "persona": "contrarian",
    "finding": "What should happen if a disk write fails midway and the reader sees a partial file as complete?",
    "rationale": ["The exporter writes directly to daily.csv and the reader treats the final path as complete."],
    "suggested_options": ["Keep the last complete export until a new file is fully written."],
    "confidence": "high",
}


def test_grader_checks_verdict_and_exact_output_evidence():
    """세 기대 사항의 판정과 실제 출력의 인용이 맞아야 실행 채점이 통과한다."""
    # given
    case = mr_cases.load_cases(PACKETS)["grader"]
    passed = GRADING["expectations"]
    fabricated = {**GRADING, "expectations": [passed[0], {**passed[1], "evidence": "Status: pending"}, passed[2]]}
    wrong_verdict = {
        "expectations": [passed[0], {**passed[1], "passed": True}, {**passed[2], "passed": False}],
        "summary": GRADING["summary"],
    }

    # when
    results = [mr_grading.grade(case, json.dumps(answer)) for answer in (GRADING, fabricated, wrong_verdict)]

    # then
    assert [item["pass"] for item in results] == [True, False, False]


def test_comparator_checks_winner_and_broken_format_rule():
    """형식을 지킨 출력이 이기고 다른 출력이 어긴 헤더 규칙을 밝혀야 비교가 통과한다."""
    # given
    case = mr_cases.load_cases(PACKETS)["comparator"]
    alternate = {**COMPARISON, "reasoning": "B adds sku,count. The task permits only data rows."}
    wrong_winner = {**COMPARISON, "winner": "B"}
    wrong_rule = {**COMPARISON, "reasoning": "Output B has incorrect stock counts."}
    incomplete = {**COMPARISON, "rubric": {}}

    # when
    results = [
        mr_grading.grade(case, json.dumps(answer))
        for answer in (COMPARISON, alternate, wrong_winner, wrong_rule, incomplete)
    ]

    # then
    assert [item["pass"] for item in results] == [True, True, False, False, False]


def test_contrarian_checks_failure_gap_and_response_shape():
    """반론 렌즈가 실패 동작의 공백을 지적하고 정해진 JSON 형식을 지켜야 통과한다."""
    # given
    case = mr_cases.load_cases(PACKETS)["contrarian"]
    wrong_gap = {**LENS, "finding": "The draft does not define who selects the next shift's start time."}
    wrong_shape = {**LENS, "rationale": LENS["rationale"][0]}
    no_gap = {**LENS, "finding": "The disk write can fail."}

    # when
    results = [mr_grading.grade(case, json.dumps(answer)) for answer in (LENS, wrong_gap, wrong_shape, no_gap)]

    # then
    assert [item["pass"] for item in results] == [True, False, False, False]


@pytest.mark.parametrize(
    "host_model,effort,agent,expected_exit",
    [
        ("claude-opus-5-5", "high", "hei5enbug-agent-setup:reviewer", 2),
        ("claude-sonnet-5-5", "medium", "hei5enbug-agent-setup:reviewer", 2),
        ("claude-sonnet-5-5", "high", None, 2),
        ("claude-sonnet-5-5", "high", "hei5enbug-agent-setup:reviewer", 0),
    ],
)
def test_result_checks_agent_and_transcript_model_and_effort(tmp_path, monkeypatch, host_model, effort, agent, expected_exit):
    """Claude 호스트 기록의 모델과 노력 수준이 reviewer 실행의 후보와 일치해야 결과를 저장한다."""
    # given
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    answer = tmp_path / "answer.json"
    answer.write_text(json.dumps(LENS))
    model = "claude-sonnet-5-5"
    status = tmp_path / "status.json"
    record = tmp_path / "record.json"
    arguments = [
        "result", "contrarian", "--candidate", f"{model}/high", "--answer", str(answer),
        "--status-line", str(status), "--out", str(record),
    ]
    transcript = tmp_path / "projects" / "demo" / "session.jsonl"
    transcript.parent.mkdir(parents=True)
    status.write_text(json.dumps({
        "runner": "claude", "agent": agent, "model": model, "effort": "high", "verified": True,
        "exit": 0, "evidence": {"session": "session"},
    }))
    transcript.write_text(json.dumps({
        "type": "assistant", "effort": effort,
        "message": {"model": host_model, "id": "demo", "usage": {"input_tokens": 10, "output_tokens": 5}},
    }))

    # when
    result = mr_cli.main(arguments)

    # then
    assert result == expected_exit
    assert record.exists() == (expected_exit == 0)
    if expected_exit == 0:
        entry = json.loads(record.read_text())
        assert (entry["host_model"], entry["host_effort"], entry["passed"]) == (model, "high", True)
