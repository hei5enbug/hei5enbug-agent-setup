"""The cost tie is applied per solved case, and incomplete trials decide no winner."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness.role_selection import select
from harness.role_records import fixed_high_decisions


def row(case, model, cost, wall, passed=True, effort="high"):
    return {"role": "reviewer", "case": case, "model": model, "effort": effort, "rep": 1,
            "passed": passed, "cost_usd": cost, "wall_seconds": wall}


def test_cost_tie_uses_the_cost_per_case_instead_of_the_three_case_total():
    """비용 동점은 세 사례의 합계가 아닌 사례당 비용으로 판정한다."""
    # given
    rows = [row(case, model, cost, wall) for case in ("A", "B", "C")
            for model, cost, wall in (("fast", 0.06, 10), ("cheap", 0.015, 20))]
    spec = {"reviewer": {"cases": ["A", "B", "C"], "models": ["fast", "cheap"]}}

    # when
    decision = select(rows, spec)["reviewer"]

    # then
    assert decision["winner"] == "fast"


def test_a_missing_approved_escalation_keeps_the_decision_open():
    """승인된 상위 노력 실행이 빠지면 선택을 미결정으로 남긴다."""
    # given
    rows = [row("A", "demo", 0.01, 10, False)]
    spec = {"reviewer": {"cases": ["A"], "models": ["demo"], "efforts": ["high", "xhigh"]}}

    # when
    decision = select(rows, spec)["reviewer"]

    # then
    assert decision["status"] == "not decided"
    assert decision["missing"] == ["reviewer:A:demo:xhigh"]


def test_a_failed_effort_is_included_in_the_cost_of_a_successful_retry():
    """성공한 재시도의 비용에는 앞서 실패한 노력도 포함한다."""
    # given
    rows = [row("A", "demo", 0.02, 20, False), row("A", "demo", 0.03, 30, True, "xhigh")]
    spec = {"reviewer": {"cases": ["A"], "models": ["demo"], "efforts": ["high", "xhigh"]}}

    # when
    decision = select(rows, spec)["reviewer"]

    # then
    assert decision["winner"] == "demo"
    assert decision["totals"]["demo"]["cost"] == 0.05
    assert decision["totals"]["demo"]["wall"] == 50


def test_unknown_earlier_cost_prevents_a_passing_candidate_choice():
    """통과 후보의 이전 비용이 불완전하면 효율 선택을 확정하지 않는다."""
    # given
    trial = {**row("A", "demo", 0.03, 30), "earlier_cost_complete": False}
    spec = {"reviewer": {"cases": ["A"], "models": ["demo"]}}

    # when
    decision = select([trial], spec)["reviewer"]

    # then
    assert decision["status"] == "not decided"
    assert decision["winner"] is None


def test_a_case_retry_does_not_establish_a_fixed_high_pin():
    """실패 사례의 상위 노력 재시도는 고정 high 핀의 통과로 보지 않는다."""
    # given
    rows = [row("A", "retry", 0.01, 10, False), row("A", "retry", 0.02, 20, True, "xhigh"),
            row("A", "fixed", 0.20, 20)]
    specs = {"reviewer": {"cases": ["A"], "models": ["retry", "fixed"], "efforts": ["high", "xhigh"]}}

    # when
    observed = select(rows, specs)["reviewer"]
    fixed = fixed_high_decisions(rows, specs)["reviewer"]

    # then
    assert observed["winner"] == "retry"
    assert fixed["winner"] == "fixed"
    assert fixed["eligible"] == ["fixed"]


def test_owner_case_adjudication_prevents_a_model_choice():
    """사례 판정이 소유자에게 남아 있으면 모델을 선택하지 않는다."""
    # given
    specs = {"reviewer": {"cases": ["A"], "models": ["demo"], "adjudication_pending": ["A"]}}

    # when
    decision = select([row("A", "demo", 0.01, 10)], specs)["reviewer"]

    # then
    assert decision["status"] == "not decided"
    assert decision["pending_cases"] == ["A"]
    assert "winner" not in decision


def test_discrimination_requires_all_repetitions_and_records_exclusions():
    """첫 회 결과가 같아도 두 번 다 통과한 후보가 한 명이면 그 사례만 비교에 남긴다."""
    # given
    rows = [dict(row(case, model, 0.01, 10, passed), rep=rep)
            for case, scores in {"split": ((True, True), (True, False)),
                                 "tie": ((True, False), (False, True))}.items()
            for model, results in zip(("alpha", "beta"), scores)
            for rep, passed in enumerate(results, 1)]
    spec = {"reviewer": {"cases": ["split", "tie"], "models": ["alpha", "beta"],
                         "repetitions": {"split": 2, "tie": 2}, "discriminating_only": True}}

    # when
    decision = select(rows, spec)["reviewer"]

    # then
    assert decision["cases"] == ["split"]
    assert decision["excluded_cases"] == ["tie"]
    assert decision["winner"] == "alpha"


def test_missing_repeat_cannot_be_excluded_as_a_tie():
    """첫 회에 모두 통과해도 필수 재측정이 빠지면 동점으로 처리하지 않는다."""
    # given
    rows = [row("A", model, 0.01, 10) for model in ("alpha", "beta")]
    spec = {"reviewer": {"cases": ["A"], "models": ["alpha", "beta"],
                         "repetitions": {"A": 2}, "discriminating_only": True}}

    # when
    decision = select(rows, spec)["reviewer"]

    # then
    assert decision["status"] == "not decided"
    assert "incomplete" in decision["reason"]
    assert "excluded_cases" not in decision
