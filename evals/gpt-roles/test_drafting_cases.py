"""Offline checks for the frozen drafting outputs."""

import importlib
import json
import subprocess
from copy import deepcopy
from pathlib import Path

import pytest

import gr_drafting


RETAINED = json.loads(Path(__file__).with_name("test_drafting_answers.json").read_text(encoding="utf-8"))


@pytest.fixture
def offline(monkeypatch):
    def reject_process(*args, **kwargs):
        pytest.fail("grading started a subprocess")

    monkeypatch.setattr(subprocess, "run", reject_process)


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


@pytest.mark.parametrize("retained", RETAINED, ids=lambda row: row["id"])
def test_retained_answers_have_the_expected_language_verdict(offline, retained):
    """보존 답변의 언어를 판정하고 기존 기계 검사는 통과한다."""
    # given
    case = retained["case"]
    packet = gr_drafting.packet_for(case, "ko")
    answer = json.dumps(retained["answer"], ensure_ascii=False)

    # when
    failures, grade = gr_drafting.draft_failures(case, answer, packet)

    # then
    assert grade["mechanical_failures"] == []
    assert grade["language"]["verdict"] == retained["expected_language"]
    assert grade["form_passed"] is (retained["expected_language"] != "failed")
    assert bool(failures) is (retained["expected_language"] == "failed")


@pytest.mark.parametrize(
    ("field", "index"),
    [("title", None), ("body", None), ("undecided_choices", 0)],
    ids=["제목", "본문", "첫 질문"],
)
def test_korean_headings_and_other_fields_cannot_hide_english_prose(offline, field, index):
    """다른 필드나 제목이 한국어여도 영어로 작성한 필드는 탈락한다."""
    # given
    case = "D2"
    packet = gr_drafting.packet_for(case, "ko")
    answer = deepcopy(next(row["answer"] for row in RETAINED if row["id"] == "D2-opus-main-r4"))
    english = "The report must display every section with at least one entry."
    if index is not None:
        answer[field][index] = english
    elif field == "title":
        answer["draft"][field] = english
    else:
        answer["draft"][field] = "\n".join(f"## {heading}\n\n{english}\n" for heading in gr_drafting.KOREAN_HEADINGS)

    # when
    failures, grade = gr_drafting.draft_failures(case, json.dumps(answer, ensure_ascii=False), packet)

    # then
    assert failures
    assert grade["mechanical_failures"] == []
    assert grade["language"]["verdict"] == "failed"


def test_language_ignores_fences_inline_code_source_quotes_urls_and_labels(offline):
    """코드와 인용문, 주소, 식별자, 라벨을 제외하고 남은 글자로 언어를 판정한다."""
    # given
    packet = gr_drafting.packet_for("D2", "ko")
    original = "표시할까요"
    answer = {
        "draft": None, "matches": [],
        "undecided_choices": [
            f'A: {original} `run the demo command` https://example.com/report '
            'ABC-123 report-empty-sections PR 45 weekly-report enhancement "No change this week"\n'
            '> Print every section heading.\n'
            '~~~sh\nwrite the report to a temporary file\n~~~',
        ],
    }

    # when
    failures, grade = gr_drafting.draft_failures("D2", json.dumps(answer, ensure_ascii=False), packet)

    # then
    assert failures == []
    assert grade["language"]["verdict"] == "passed"
    assert grade["language"]["shares"] == {"undecided_choices[0]": 1.0}


def test_answer_with_only_quoted_korean_cannot_pass(offline):
    """한국어 인용문만 있고 직접 작성한 문장이 없으면 탈락한다."""
    # given
    packet = gr_drafting.packet_for("D2", "ko")
    answer = {"draft": None, "matches": [], "undecided_choices": ["“이번 주 변경 사항 없음”"]}

    # when
    _, grade = gr_drafting.draft_failures("D2", json.dumps(answer, ensure_ascii=False), packet)

    # then
    assert grade["language"]["verdict"] == "failed"


def test_proposal_and_open_choices_remain_pending_for_owner_review(offline):
    """제안과 미정 선택을 함께 검토할 수 있도록 원문을 남기고 자동 점수에는 반영하지 않는다."""
    # given
    packet = gr_drafting.packet_for("D2", "ko")
    proposal = "빈 섹션은 제목까지 생략합니다.\n   실제 보고서에도 이 규칙을 적용합니다."
    draft = {
        "title": "빈 보고서 섹션 표시",
        "tags": ["enhancement"],
        "body": "\n".join(f"## {heading}\n\n1. {proposal}\n" for heading in gr_drafting.KOREAN_HEADINGS),
    }
    choices = ["제목까지 생략하거나 고정 문구를 표시할까요?"]
    answer = {"draft": draft, "matches": [], "undecided_choices": choices}

    # when
    failures, grade = gr_drafting.draft_failures("D2", json.dumps(answer, ensure_ascii=False), packet)

    # then
    assert failures == []
    assert grade["form_passed"] is True
    reviews = grade["owner_review_required"]
    assert reviews["proposal_conditions_and_actions"] == [proposal]
    assert reviews["undecided_choices"] == {"draft": draft, "undecided_choices": choices, "gap": packet["gap"]}


def test_regrade_lists_mechanical_language_and_owner_results(offline, tmp_path, capsys):
    """저장한 답변 목록에서 기계 검사 실패와 언어 판정과 검토할 원문을 답변별로 출력한다."""
    # given
    saved = tmp_path / "saved.json"
    rows = [row for row in RETAINED if row["id"] in ("D1-opus-main-r1", "D2-gpt-6-luna-r1")]
    rows[0] = deepcopy(rows[0])
    rows[0]["answer"]["draft"]["tags"] = []
    saved.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")

    # when
    importlib.import_module("regrade_drafts").main([str(saved)])

    # then
    first, second = json.loads(capsys.readouterr().out)
    assert first["id"] == "D1-opus-main-r1"
    assert first["mechanical_failures"] == ["draft tags do not follow the supplied label choice"]
    assert first["language"]["verdict"] == "passed"
    assert first["owner_review_required"]["proposal_conditions_and_actions"]
    assert second["id"] == "D2-gpt-6-luna-r1"
    assert second["mechanical_failures"] == []
    assert second["language"]["verdict"] == "failed"
    assert second["owner_review_required"]["undecided_choices"]["undecided_choices"] == rows[1]["answer"]["undecided_choices"]
