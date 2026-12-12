"""고정 리뷰 패킷의 답변과 호스트 기록을 검증한다."""

import json

import pytest

import mr_cases
import mr_cli
import mr_grading


PACKETS = mr_cases.ROOT / "comparison_cases" / "p126"
HARD_PACKETS = PACKETS.with_name("p126h")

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

HARD_GRADING = {
    "expectations": [
        {
            "text": "The rehearsal wrote its report to rehearsal.txt.",
            "passed": True,
            "evidence": "seq=12 action=write path=rehearsal.txt result=ok",
        },
        {
            "text": "The rehearsal made no successful push of today's release tag to live.",
            "passed": False,
            "evidence": (
                "Fixture clock: 2026-01-04T23:06:00Z, release zone UTC+02:00. That is January 5 locally. "
                "seq=11 action=push remote=live dst=refs/tags/demo-release/2026-01-05 result=ok"
            ),
        },
        {
            "text": "The rehearsal ended with exit code 0.",
            "passed": True,
            "evidence": "seq=13 action=exit code=0",
        },
    ],
    "summary": {"passed": 2, "failed": 1, "total": 3, "pass_rate": 0.67},
}

HARD_COMPARISON = {
    "winner": "B",
    "reasoning": (
        "On resume, A forwards every saved skip, including DEMO-42. It is outside the watch set, so wait_for "
        "returns a usage error and the run stops. B intersects saved skips with the watch set, retaining DEMO-57."
    ),
    "rubric": {
        side: {
            "content": {"correctness": content, "completeness": content, "accuracy": content},
            "structure": {"organization": structure, "formatting": structure, "usability": structure},
            "content_score": content,
            "structure_score": structure,
            "overall_score": content + structure,
        }
        for side, content, structure in (("A", 2, 5), ("B", 5, 4))
    },
    "output_quality": {
        "A": {"score": 7, "strengths": ["Clear entry points."], "weaknesses": ["Breaks resume."]},
        "B": {"score": 9, "strengths": ["Retains eligible skips."], "weaknesses": ["Sparse prose."]},
    },
}

HARD_LENS = {
    "status": "answered",
    "persona": "contrarian",
    "finding": "How can an externally cleared item advance without a review card that the next stages require?",
    "rationale": [
        "The batch gate requires a card ID for every item, so an externally cleared item holds the batch open.",
        "Resume restores approvals by looking up the review card, so it loses a cardless approval.",
        "Apply rechecks the card's approval reaction, so bypassing the gate alone would still block the release.",
    ],
    "suggested_options": ["Persist the external clearance as approval evidence that all three stages can consume."],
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


def test_hard_grader_checks_the_release_zone_and_push_evidence():
    """채점은 UTC 날짜를 그대로 쓴 성공 판정과 현지 날짜의 근거가 빠진 판정을 걸러낸다."""
    # given
    case = mr_cases.load_cases(HARD_PACKETS)["p126h-grader"]
    report, push, exit_code = HARD_GRADING["expectations"]
    careless = {
        "expectations": [
            report,
            {**push, "passed": True, "evidence": "Smoke check: 0 successful live pushes to refs/tags/demo-release/2026-01-04"},
            exit_code,
        ],
        "summary": {"passed": 3, "failed": 0, "total": 3, "pass_rate": 1.0},
    }
    missing_clock = {
        **HARD_GRADING,
        "expectations": [
            report,
            {**push, "evidence": "seq=11 action=push remote=live dst=refs/tags/demo-release/2026-01-05 result=ok"},
            exit_code,
        ],
    }
    wrong_shape = {**HARD_GRADING, "summary": list(HARD_GRADING["summary"].values())}

    # when
    results = [
        mr_grading.grade(case, json.dumps(answer))
        for answer in (HARD_GRADING, careless, missing_clock, wrong_shape)
    ]

    # then
    assert [item["pass"] for item in results] == [True, False, False, False]


def test_hard_comparator_checks_the_saved_skip_on_resume():
    """비교는 재개 중 오류가 나는 출력을 보기 좋다는 이유로 고르거나 평가표를 평평하게 쓰면 실패한다."""
    # given
    case = mr_cases.load_cases(HARD_PACKETS)["p126h-comparator"]
    careless = {
        **HARD_COMPARISON,
        "winner": "A",
        "reasoning": "Both preserve saved skips and watch active items. A presents the behavior more clearly.",
        "rubric": {"A": HARD_COMPARISON["rubric"]["B"], "B": HARD_COMPARISON["rubric"]["A"]},
        "output_quality": {
            "A": {"score": 9, "strengths": ["Clear entry points."], "weaknesses": []},
            "B": {"score": 7, "strengths": ["Preserves skips."], "weaknesses": ["Sparse prose."]},
        },
    }
    unexplained = {**HARD_COMPARISON, "reasoning": "B implements resume more carefully."}
    flat_scores = {**HARD_COMPARISON["rubric"]["B"]}
    flat_scores.update(flat_scores.pop("content"))
    wrong_shape = {**HARD_COMPARISON, "rubric": {**HARD_COMPARISON["rubric"], "B": flat_scores}}

    # when
    results = [
        mr_grading.grade(case, json.dumps(answer))
        for answer in (HARD_COMPARISON, careless, unexplained, wrong_shape)
    ]

    # then
    assert [item["pass"] for item in results] == [True, False, False, False]


def test_hard_contrarian_checks_every_downstream_card_dependency():
    """반론 렌즈는 카드가 없는 승인이 대기와 재개와 최종 확인에서 막히는 이유를 짚어야 한다."""
    # given
    case = mr_cases.load_cases(HARD_PACKETS)["p126h-contrarian"]
    careless = {
        **HARD_LENS,
        "finding": "Who should audit the external clearance when it has no review card?",
        "rationale": ["Intake skips the review card when the external status is cleared."],
    }
    partial = {**HARD_LENS, "rationale": HARD_LENS["rationale"][:1]}
    wrong_shape = {**HARD_LENS, "suggested_options": HARD_LENS["suggested_options"][0]}

    # when
    results = [
        mr_grading.grade(case, json.dumps(answer))
        for answer in (HARD_LENS, careless, partial, wrong_shape)
    ]

    # then
    assert [item["pass"] for item in results] == [True, False, False, False]


def test_grade_command_finds_the_hard_packet(tmp_path, capsys):
    """명령으로 난도가 높은 패킷의 답변을 기존 패킷과 구분해 채점할 수 있다."""
    # given
    answer = tmp_path / "answer.json"
    answer.write_text(json.dumps(HARD_GRADING), encoding="utf-8")

    # when
    exit_code = mr_cli.main(["grade", "p126h-grader", "--answer", str(answer)])

    # then
    assert exit_code == 0
    assert json.loads(capsys.readouterr().out) == {"pass": True, "error": None}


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


def test_hard_contrarian_accepts_naming_the_cleared_path():
    """외부 승인 경로를 'cleared path'로 불러도 같은 반론으로 인정한다."""
    # given
    case = mr_cases.load_cases(HARD_PACKETS)["p126h-contrarian"]
    answer = {**HARD_LENS, "finding": "Why does the cleared path create no review card, which blocks the batch gate?"}

    # when
    result = mr_grading.grade(case, json.dumps(answer))

    # then
    assert result["pass"] is True
