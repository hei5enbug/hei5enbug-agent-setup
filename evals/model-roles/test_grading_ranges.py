"""A supporting range can overlap another already-cited evidence group."""

import mr_grading


def test_two_distinct_citations_can_cover_overlapping_evidence_groups():
    """서로 다른 인용이 있으면 일부 겹치는 줄 범위도 근거로 인정한다."""
    # given
    groups = [[{"file": "batch.py", "start": 32, "end": 33}],
              [{"file": "batch.py", "start": 27, "end": 30}]]

    # when
    covered = mr_grading.cites_related("batch.py:33", "The retry list is reordered at batch.py:27-32.", groups)
    repeated = mr_grading.cites_related("batch.py:27-33", "The same range is batch.py:27-33.", groups)

    # then
    assert covered is True
    assert repeated is False
