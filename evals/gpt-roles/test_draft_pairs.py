"""Near-identical passing outputs are ties without an owner page."""

import copy

from render_draft_pairs import compare_pair, normalized


def result(text="확인할 내용을 먼저 정합니다."):
    return {"draft": None, "matches": [], "undecided_choices": [text]}


def test_normalization_ignores_only_case_unicode_form_and_whitespace():
    """정규화는 대소문자, 유니코드 표기, 공백 차이만 없앤다."""
    # given
    first = result("확인할 내용을 먼저 정합니다. ABC")
    second = result("확인할  내용을\n먼저 정합니다. abc")

    # when
    comparison = compare_pair(first, second, True)

    # then
    assert normalized("Ａ  B") == "a b"
    assert comparison["automatic_tie"] is True
    assert comparison["normalized_similarity"] == 1


def test_issue_identity_and_failed_contracts_prevent_an_automatic_tie():
    """이슈 번호가 다르거나 계약 검사를 실패하면 유사해도 자동 동점으로 두지 않는다."""
    # given
    first = result("검토 " * 100)
    first["matches"] = [{"number": 12, "kind": "duplicate", "link": "https://example.com/12"}]
    second = copy.deepcopy(first)
    second["matches"][0]["number"] = 13

    # when
    different_identity = compare_pair(first, second, True)
    failed = compare_pair(first, first, False)

    # then
    assert different_identity["normalized_similarity"] >= 0.95
    assert different_identity["automatic_tie"] is False
    assert failed["automatic_tie"] is False


def test_differing_questions_still_require_owner_judgment():
    """질문의 내용이 다르면 소유자 판정을 받는다."""
    # given
    first = result("빈 팀 제목을 남길지 정해야 합니다.")
    second = result("월간 보고서까지 공통 규칙을 적용할지 확인해 주세요.")

    # when
    comparison = compare_pair(first, second, True)

    # then
    assert comparison["normalized_similarity"] < 0.95
    assert comparison["automatic_tie"] is False
