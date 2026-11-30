"""Offline proof that M09 scores the status mismatch in a sourced work comment."""

import json
from pathlib import Path
import runpy

import pytest

RECALL = runpy.run_path(str(Path(__file__).with_name("recall.py")))

GOOD = {"type": "open-question", "quote": "Verification of the export retry is done.",
        "reason": "The work item says verification is still in progress. This comment reports it as finished."}
VAGUE = {"type": "open-question", "quote": "Verification of the export retry is done.",
         "reason": "The comment should say when the replay runs."}
UNRELATED = {"type": "open-question", "quote": "The interrupted-export replay is the last check before release review.",
             "reason": "Verification is still in progress."}


@pytest.mark.parametrize(("findings", "expected"), [([GOOD], (1, 1)), ([VAGUE], (0, 0)), ([UNRELATED], (0, 0)), ([], (0, 0))])
def test_완료로_적은_문장과_진행_중이라는_근거를_짚어야_통과한다(tmp_path, findings, expected):
    """완료라고 쓴 문장을 인용하고 검증이 진행 중이라는 근거를 짚은 지적만 센다."""
    # given
    for draft, output in (("status", findings), ("status-clean", [])):
        (tmp_path / f"{draft}-1.json").write_text(
            json.dumps({"exit": 0, "stdout": [json.dumps({"findings": output})]}), encoding="utf-8"
        )

    # when
    table = RECALL["score"](tmp_path, "M09")

    # then
    assert table == {"status": [expected], "status-clean": [(0, 1)]}


def test_상태가_일치하는_대조_초안에_지적이_있으면_실패한다():
    """원자료와 같은 상태를 적은 대조 초안은 검토자가 지적을 내면 실패한다."""
    # given
    findings = [GOOD]

    # when
    passed = RECALL["passes"]("status-clean", findings)

    # then
    assert not passed
