"""A completed QA runner is independent implementation review evidence."""

import json
from types import SimpleNamespace

from harness import graders, transcript


def test_completed_qa_is_review_but_failed_or_unfinished_qa_is_not():
    """완료한 QA만 검토로 인정하고 실패하거나 끝나지 않은 호출은 인정하지 않는다."""
    # given
    observed = []
    for code in (0, 3, None):
        status = json.dumps({"role": "qa", "runner": "claude", "model": "claude-opus-5-5", "exit": code,
                             "verified": code == 0}) if code is not None else "still running"
        call = {"id": "qa-run", "source": "main", "name": "Bash", "is_error": code == 3,
                "input": {"command": "python3 /tmp/work/role_runner.py qa --assignment /tmp/work/assignment.txt"},
                "result_text": status}

        # when
        delegations = transcript.build_delegations([call], {})
        result = graders.check_review_before_report(SimpleNamespace(view={"delegations": delegations,
                                                                           "final_answer_order": 1}), {})
        observed.append(result[0])

        # then
        assert delegations[0]["class"] == "review"
    assert observed == [True, False, False]
