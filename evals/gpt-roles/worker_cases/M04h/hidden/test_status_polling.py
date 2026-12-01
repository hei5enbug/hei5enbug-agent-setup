import pytest

from monitor.status import ProbeInterrupted, wait_for_status
from monitor.transport import FrameCutoff, read_status


class Clock:
    def __init__(self):
        self.now = 100
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, duration):
        self.sleeps.append(duration)
        self.now += duration


def test_transient_frame():
    """프레임이 끊기면 남은 시간을 그대로 전달하고 일시 중단으로 바꾼다."""
    # given
    spent = []

    def cutoff(remaining):
        spent.append(remaining)
        raise FrameCutoff("short read")

    # when
    with pytest.raises(ProbeInterrupted, match="short read"):
        read_status(cutoff, 1.25)
    # then
    assert spent == [1.25]


def test_non_frame_error():
    """다른 전송 오류는 같은 예외 객체를 호출자에게 전달한다."""
    # given
    failure = TimeoutError("transport deadline")

    def fail(_):
        raise failure

    # when
    with pytest.raises(TimeoutError) as caught:
        read_status(fail, 1.25)
    # then
    assert caught.value is failure


def test_interruption_and_pending():
    """조회가 여러 번 끊겨도 대기를 남은 시간만큼으로 줄여 기한에 종료한다."""
    # given
    time = Clock()
    budgets = []

    def interrupted(remaining):
        budgets.append(remaining)
        if len(budgets) <= 4:
            raise ProbeInterrupted("interrupted")
        return "pending"

    # when
    result = wait_for_status(interrupted, 4.25, time, time.sleep)
    # then
    assert result == "timed-out"
    assert budgets == [4.25, 3.25, 2.25, 1.25, 0.25]
    assert time.sleeps == [1, 1, 1, 1, 0.25]


@pytest.mark.parametrize("cost", [2, 3])
def test_late_success(cost):
    """최종 상태가 기한에 닿거나 기한을 넘기면 시간 초과를 반환한다."""
    # given
    time = Clock()

    def late(_):
        time.now += cost
        return "ready"

    # when
    result = wait_for_status(late, 2, time, time.sleep)
    # then
    assert result == "timed-out"
    assert time.sleeps == []
