import pytest

from launch.direct import start_now
from launch.queue import start_queued
from launch.recovery import resume_pending


@pytest.mark.parametrize(("start", "job", "attempt"), [
    (start_now, "demo-build", "manual"),
    (start_queued, "demo-build", "queue"),
    (resume_pending, {"job": "demo-build", "attempt": "demo-retry"}, "demo-retry"),
])
@pytest.mark.parametrize("decision", ["denied", "error", "approved"])
def test_gates_each_start(start, job, attempt, decision):
    """어느 진입점에서도 승인 확인이 먼저 실행되며 승인된 작업만 한 번 시작된다."""
    # given
    calls = []
    receipt = object()

    def approve(*args):
        calls.append(("approve", *args))
        if decision == "error":
            raise RuntimeError("demo approval unavailable")
        return decision == "approved"

    def runner(*args):
        calls.append(("run", *args))
        return receipt

    expected_calls = [("approve", "demo-build", attempt)]
    expected_result = False
    if decision == "approved":
        expected_calls.append(("run", "demo-build", attempt))
        expected_result = receipt

    # when
    result = start(job, approve, runner)

    # then
    assert result is expected_result
    assert calls == expected_calls
