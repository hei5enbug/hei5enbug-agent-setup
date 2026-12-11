"""Offline checks for the frozen role cases."""

import json
from pathlib import Path
from unittest.mock import Mock

import gr_validation


def test_new_alternative_case_accepts_equivalent_findings_and_rejects_extra_claims():
    """대안 누락을 짚은 답은 통과하고 근거 없는 추가 지적은 실패한다."""
    # given
    _, definition = gr_validation.source_definition("M09")
    good = {"location": "design.txt:10", "problem": "A stable submission address makes create-only PUT viable.",
            "effect": "Replay acknowledges an occupied address without a second artifact, unlike an expired POST key."}
    bad = {"location": "design.txt:10", "problem": "Require a hosted database.", "effect": "Local storage is invalid."}
    answer = lambda findings: "```json\n" + json.dumps({"findings": findings}) + "\n```"

    # when
    passing = gr_validation.gr_cases.mr_grading.grade(definition, answer([good]), Mock(return_value=True))
    failing = gr_validation.gr_cases.mr_grading.grade(definition, answer([good, bad]), Mock(side_effect=[True, True, False, False]))

    # then
    assert passing["pass"] is True
    assert failing["pass"] is False


def test_qa_packet_contains_requirements_without_expected_verdicts(tmp_path, monkeypatch):
    """QA에 주는 조건은 요구사항이며 숨긴 결함 설명을 포함하지 않는다."""
    # given
    gr_validation.install()
    work = tmp_path / "run"
    work.mkdir()
    case = gr_validation.gr_cases.CASES["QA-M06h"]
    seen = {}
    def capture(argv, cwd, model, effort):
        seen["assignment"] = Path(argv[argv.index("--assignment") + 1]).read_text()
        raise RuntimeError("captured before the model call")
    monkeypatch.setattr(gr_validation.gr_run, "run_and_verify", capture)

    # when
    try:
        gr_validation.run_case(case, "gpt-6.2-sol", work, tmp_path, 1)
    except RuntimeError:
        pass

    # then
    for identifier, _, expected in gr_validation.CONDITIONS["M06h"]:
        assert gr_validation.CONDITION_REQUESTS[identifier] in seen["assignment"]
        assert expected not in seen["assignment"]
