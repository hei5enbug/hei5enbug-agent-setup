import pytest

from monitor.status import ProbeInterrupted, wait_for_status


class Clock:
    def __init__(self):
        self.now = 0
        self.probes = []

    def read(self):
        return self.now

    def sleep(self, delay):
        self.now += delay

    def probe(self, outcomes):
        self.probes.append(self.now)
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


@pytest.mark.parametrize(("outcomes", "timeout", "status", "probe_times", "finished"), [
    ([ProbeInterrupted()] * 3 + ["demo-ready"], 4, "demo-ready", [0, 1, 2, 3], 3),
    ([ProbeInterrupted()] * 9, 3.5, "timed-out", [0, 1, 2, 3], 3.5),
    (["pending", ProbeInterrupted(), "demo-cancelled"], 4, "demo-cancelled", [0, 1, 2], 2),
    ([], 0, "timed-out", [], 0),
])
def test_deadline_controls_retry(outcomes, timeout, status, probe_times, finished):
    """일시 중단은 정해진 시각까지 재시도하고 기한이 지나면 새 조회를 시작하지 않는다."""
    # given
    clock = Clock()
    sequence = iter(outcomes)

    # when
    result = wait_for_status(lambda: clock.probe(sequence), clock.read, clock.sleep, timeout=timeout)

    # then
    assert result == status
    assert clock.probes == probe_times
    assert clock.now == finished


def test_permanent_error_is_propagated():
    """영구 오류는 즉시 그대로 전달한다."""
    # given
    clock = Clock()
    error = ValueError("demo invalid job")
    sequence = iter([error])

    # when
    with pytest.raises(ValueError) as raised:
        wait_for_status(lambda: clock.probe(sequence), clock.read, clock.sleep, timeout=5)

    # then
    assert raised.value is error
    assert clock.probes == [0]
    assert clock.now == 0
