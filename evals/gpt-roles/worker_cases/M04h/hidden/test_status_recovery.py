from unittest.mock import Mock

import pytest

from monitor.recovery import restore
from monitor.status import SourceUnavailable
from monitor.transport import FrameCutoff

from test_status_polling import Clock


@pytest.mark.parametrize("primary_cost", [2, 4])
def test_remaining_budget(primary_cost):
    """보조 조회는 주 조회가 쓴 시간을 뺀 기한만 사용한다."""
    # given
    time = Clock()
    budgets = []

    def primary(remaining):
        budgets.append(("primary", remaining))
        time.now += primary_cost
        raise SourceUnavailable("primary unavailable")

    def backup(remaining):
        budgets.append(("backup", remaining))
        raise FrameCutoff("incomplete frame")

    # when
    result = restore(primary, backup, 4, time, time.sleep, interval=1.25)
    # then
    assert result == "timed-out"
    if primary_cost == 2:
        assert budgets == [("primary", 4), ("backup", 2), ("backup", 0.75)]
        assert time.sleeps == [1.25, 0.75]
    else:
        assert budgets == [("primary", 4)]
        assert time.sleeps == []


def test_failed_backup():
    """보조 조회도 사용할 수 없으면 원래 예외를 전달한다."""
    # given
    time = Clock()
    primary = Mock(side_effect=SourceUnavailable("primary unavailable"))
    unavailable = SourceUnavailable("backup unavailable")
    backup = Mock(side_effect=unavailable)
    # when
    with pytest.raises(SourceUnavailable) as caught:
        restore(primary, backup, 2, time, time.sleep)
    # then
    assert caught.value is unavailable
    primary.assert_called_once_with(2)
    backup.assert_called_once_with(2)
    assert time.sleeps == []
