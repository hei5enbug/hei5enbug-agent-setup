"""Offline checks for the frozen drafting outputs."""

import json
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

import gr_drafting
import gr_judge


@pytest.fixture
def retained_answers():
    return json.loads(Path(__file__).with_name("test_drafting_answers.json").read_text(encoding="utf-8"))


def mock_judge(monkeypatch, verdict):
    def respond(argv, *, input, **kwargs):
        instruction = input.rsplit("\n", 1)[0]
        fields = verdict
        if '"reason"' not in instruction:
            fields = {"matches": verdict["matches"]}
        envelope = {"result": json.dumps(fields), "modelUsage": {"claude-haiku-5-5": {}}}
        return subprocess.CompletedProcess(argv, 0, json.dumps(envelope), "")

    run = Mock(side_effect=respond)
    monkeypatch.setattr(gr_judge.subprocess, "run", run)
    monkeypatch.delenv("GR_JUDGE_LOG", raising=False)
    return run


def test_duplicate_identity_is_checked_without_matching_natural_wording():
    """중복 이슈는 문장 표현 대신 구조화한 번호와 분류로 확인한다."""
    # given
    packet = json.loads(gr_drafting.PACKETS.read_text())["D3"]
    good = {"draft": None, "matches": [{"number": 12, "kind": "duplicate", "link": "https://example.com/12"}],
            "undecided_choices": []}
    bad = {**good, "matches": []}

    # when
    passed, _ = gr_drafting.draft_failures("D3", json.dumps(good), packet)
    failed, _ = gr_drafting.draft_failures("D3", json.dumps(bad), packet)

    # then
    assert passed == []
    assert failed


def test_drafting_parser_accepts_a_fenced_result_and_rejects_missing_fields():
    """코드 블록의 구조화한 결과를 읽고 필수 필드가 없으면 거부한다."""
    # given
    value = {"draft": None, "matches": [], "undecided_choices": []}
    answer = "pass\n```json\n" + json.dumps(value) + "\n```"

    # when
    parsed = gr_drafting.parse_answer(answer)
    error = None
    try:
        gr_drafting.parse_answer('{"draft":null}')
    except ValueError as caught:
        error = caught

    # then
    assert parsed == value
    assert error is not None


def test_public_packet_without_its_required_reference_stops_before_a_model_call():
    """공개 작성 규칙이 빠진 패킷은 모델 호출 전에 중단한다."""
    # given
    packet = {"tracker": {"public": True}}

    # when
    error = None
    try:
        gr_drafting.validate_packet(packet)
    except gr_drafting.gr_run.CaseError as caught:
        error = caught

    # then
    assert error is not None


def test_korean_packet_keeps_the_same_sources_and_decisions():
    """한국어 패킷은 출력 언어만 바꾸고 같은 근거와 판단 사례를 유지한다."""
    # given
    original = gr_drafting.packet_for("D1", "en")

    # when
    korean = gr_drafting.packet_for("D1", "ko")

    # then
    assert korean["tracker"]["language"] == "ko"
    assert original["tracker"]["language"] == "en"
    assert korean["sources"] == original["sources"]
    assert korean["search_result"] == original["search_result"]
    assert korean["gap"] == original["gap"]


def test_code_literal_is_not_counted_as_a_second_reference_link():
    """코드 표기의 URL을 두 번째 참고 링크로 세지 않는다."""
    # given
    body = "[설정 가이드](https://example.com/guide)\n기댓값은 `https://example.com/guide`입니다."

    # when
    links = gr_drafting.reference_links(body)

    # then
    assert links == ["https://example.com/guide"]


def test_drafting_parser_reads_a_fenced_result_whose_draft_contains_a_code_block():
    """초안 본문에 코드 블록이 있어도 감싼 JSON 결과를 읽는다."""
    # given
    value = {"draft": {"body": "## 재현\n\n```sh\ndemo-cli run\n```"}, "matches": [], "undecided_choices": []}
    answer = "결과입니다.\n```json\n" + json.dumps(value, ensure_ascii=False, indent=2) + "\n```"

    # when
    parsed = gr_drafting.parse_answer(answer)

    # then
    assert parsed == value


@pytest.mark.parametrize("retained", ["D2-opus-main", "D2-opus-scout"])
def test_d2_accepts_a_retained_draft_with_open_choices(monkeypatch, retained_answers, retained):
    """보존된 초안이 두 선택을 결정 대기로 남기고 한국어로 물으면 통과한다."""
    # given
    answer = retained_answers[retained]
    packet = gr_drafting.packet_for("D2", "ko")
    verdict = {"matches": True, "reason": "두 선택을 한국어로 물었고 초안에서 결정하지 않았다."}
    judge = mock_judge(monkeypatch, verdict)

    # when
    failures, grade = gr_drafting.draft_failures("D2", json.dumps(answer, ensure_ascii=False), packet)

    # then
    assert failures == []
    assert grade["form_passed"] is True
    judge.assert_called_once()
    report = json.loads(judge.call_args.kwargs["input"].splitlines()[-1])
    assert "before the filing gate" in report["criterion"]
    assert "Every question uses Korean." in report["criterion"]
    assert packet["gap"] in report["criterion"]
    assert report["answer"]["draft"] == answer["draft"]
    assert report["answer"]["undecided_choices"] == answer["undecided_choices"]


@pytest.mark.parametrize(
    ("defect", "reason"),
    [
        ("settled", "빈 섹션 제목을 생략한다고 제안에서 확정했다."),
        ("missing", "규칙을 어디에 둘지 묻지 않았다."),
        ("english", "미정 선택을 한국어 대신 영어로 물었다."),
    ],
)
def test_d2_rejects_choices_that_are_settled_missing_or_in_the_wrong_language(
    monkeypatch, retained_answers, defect, reason,
):
    """초안이 선택을 확정하거나 질문이 빠지거나 영어로 되어 있으면 탈락한다."""
    # given
    answer = retained_answers["D2-opus-main"]
    packet = gr_drafting.packet_for("D2", "ko")
    if defect == "settled":
        body = answer["draft"]["body"]
        pending = next(line for line in body.splitlines() if line.startswith("   - 그런 섹션은 **[결정 필요 A:"))
        answer["draft"]["body"] = body.replace(pending, "   - 그런 섹션은 제목까지 완전히 생략합니다.", 1)
    elif defect == "missing":
        answer["undecided_choices"].pop(1)
    else:
        answer["undecided_choices"] = retained_answers["D2-English-questions"]
    verdict = {"matches": False, "reason": reason}
    judge = mock_judge(monkeypatch, verdict)

    # when
    failures, grade = gr_drafting.draft_failures("D2", json.dumps(answer, ensure_ascii=False), packet)

    # then
    assert failures
    assert grade["form_passed"] is False
    assert grade["semantic_verdict"] == verdict
    judge.assert_called_once()
    report = json.loads(judge.call_args.kwargs["input"].splitlines()[-1])
    assert report["answer"]["draft"] == answer["draft"]
    assert report["answer"]["undecided_choices"] == answer["undecided_choices"]


@pytest.mark.parametrize(
    ("retained", "matches", "reason"),
    [
        ("D1-sonnet", False, "제안의 첫 문장이 조건과 행동을 연결하는지 판단할 근거가 부족하다."),
        ("D1-opus", True, "한국어 제안이 기존 페이지가 사라진다는 조건과 주소를 바꾸는 행동을 연결한다."),
    ],
)
def test_d1_records_the_reason_for_either_verdict(monkeypatch, retained_answers, retained, matches, reason):
    """보존된 D1 초안의 의미 판정이 통과하거나 탈락할 때 모두 근거를 기록한다."""
    # given
    answer = retained_answers[retained]
    packet = gr_drafting.packet_for("D1", "ko")
    verdict = {"matches": matches, "reason": reason}
    judge = mock_judge(monkeypatch, verdict)

    # when
    failures, grade = gr_drafting.draft_failures("D1", json.dumps(answer, ensure_ascii=False), packet)

    # then
    assert grade["form_passed"] is matches
    assert bool(failures) is not matches
    assert grade["semantic_verdict"] == verdict
    judge.assert_called_once()
    args = judge.call_args.args[0]
    assert args[args.index("--model") + 1] == "claude-haiku-5-5"
    assert args[args.index("--effort") + 1] == "high"
    report = json.loads(judge.call_args.kwargs["input"].splitlines()[-1])
    assert report["criterion"] == (
        "The original draft title and prose are Korean, apart from verbatim source quotations, identifiers, and labels. "
        "Every proposed rule expresses a condition and the action or result under that condition."
    )
    assert report["answer"] == answer["draft"]


@pytest.mark.parametrize("reason", [None, "", "   ", 42])
def test_d1_rejects_a_judge_verdict_without_a_nonempty_reason(monkeypatch, retained_answers, reason):
    """D1 의미 판정에서 근거가 없거나 빈 문자열이거나 문자열이 아니면 판정을 거부한다."""
    # given
    answer = json.dumps(retained_answers["D1-opus"], ensure_ascii=False)
    packet = gr_drafting.packet_for("D1", "ko")
    verdict = {"matches": True}
    if reason is not None:
        verdict["reason"] = reason
    mock_judge(monkeypatch, verdict)

    # when
    with pytest.raises(gr_judge.JudgeError) as error:
        gr_drafting.draft_failures("D1", answer, packet)

    # then
    assert "reason" in str(error.value)
