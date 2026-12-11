"""A supporting range can overlap another already-cited evidence group."""

import mr_grading
import pytest


def test_two_distinct_citations_can_cover_overlapping_evidence_groups():
    """서로 다른 인용이 있으면 일부 겹치는 줄 범위도 근거로 인정한다."""
    # given
    groups = [[{"file": "batch.py", "start": 32, "end": 33}],
              [{"file": "batch.py", "start": 27, "end": 30}]]

    # when
    covered = mr_grading.cites_related("batch.py:33", "The retry list is reordered at batch.py:27-32.", groups)
    repeated = mr_grading.cites_related("batch.py:27-33", "The same range is batch.py:27-33.", groups)
    repeated_list = mr_grading.cites_related("batch.py:27-33", "The same ranges are batch.py:27-33,27-33.", groups)

    # then
    assert covered is True
    assert repeated is False
    assert repeated_list is False


@pytest.mark.parametrize("citation", ["batch.py:17,27–32", "batch.py:17,27-32", "batch.py:17, 27 - 32, 40"])
def test_comma_separated_locations_keep_the_shared_path(citation):
    """한 경로 뒤에 쉼표로 나열한 줄과 범위를 각각 근거로 인정한다."""
    # given
    groups = [[{"file": "batch.py", "start": 32, "end": 33}],
              [{"file": "batch.py", "start": 27, "end": 30}]]

    # when
    covered = mr_grading.cites_related("batch.py:33", f"The retry order is shown at {citation}.", groups)

    # then
    assert covered is True


def test_comma_separated_locations_do_not_match_an_unrelated_path():
    """다른 파일의 쉼표 인용을 요구한 파일의 근거로 인정하지 않는다."""
    # given
    groups = [[{"file": "batch.py", "start": 32, "end": 33}],
              [{"file": "batch.py", "start": 27, "end": 30}]]

    # when
    covered = mr_grading.cites_related("batch.py:33", "The other order is at unrelated.py:17,27-32.", groups)

    # then
    assert covered is False
