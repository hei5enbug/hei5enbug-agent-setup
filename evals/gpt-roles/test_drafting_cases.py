"""Offline checks for the frozen drafting outputs."""

import json

import gr_drafting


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
