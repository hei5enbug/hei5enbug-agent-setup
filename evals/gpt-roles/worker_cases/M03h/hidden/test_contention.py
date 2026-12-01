from threading import Event, Thread

import pytest

from launch.dispatch import Dispatch, Job
from launch.queue import Entry, run_due
from launch.recovery import resume


@pytest.mark.parametrize("blocked_in", ["approval", "starter"])
def test_parallel_attempt(blocked_in):
    """승인이나 실행이 대기하는 동안 같은 시도만 건너뛴다."""
    # given
    entered, release, finished = Event(), Event(), Event()
    initial = Job("demo", "Initial label")
    alias = Job("demo", "Updated label")
    other = Job("other", "Other job")
    observed = []
    approvals = []

    def pause(job, attempt):
        if job is initial and attempt == 3:
            entered.set()
            if not release.wait(5):
                raise TimeoutError("fixture did not release the first attempt")

    def approve(job, attempt):
        approvals.append((job.label, attempt))
        if blocked_in == "approval":
            pause(job, attempt)
        return True

    def start(job, attempt):
        if blocked_in == "starter":
            pause(job, attempt)
        return job.label

    dispatch = Dispatch(approve, start)
    first = Thread(target=lambda: observed.append(dispatch.launch(initial, 3)), daemon=True)
    first.start()
    assert entered.wait(5)
    concurrent = []

    def try_parallel():
        concurrent.extend((
            run_due(dispatch, Entry(alias, 3)),
            resume(dispatch, alias, 3, 3),
            dispatch.launch(alias, 4),
            dispatch.launch(other, 3),
        ))
        finished.set()

    # when
    worker = Thread(target=try_parallel, daemon=True)
    worker.start()
    try:
        completed_while_blocked = finished.wait(2)
    finally:
        release.set()
        first.join(5)
        worker.join(5)
    # then
    assert completed_while_blocked
    assert not first.is_alive()
    assert not worker.is_alive()
    assert observed == ["Initial label"]
    assert concurrent == [False, False, "Updated label", "Other job"]
    assert approvals == [("Initial label", 3), ("Updated label", 4), ("Other job", 3)]


def test_nested_attempt():
    """실행기가 다른 작업을 동기 호출해도 두 작업을 완료한다."""
    # given
    outer = Job("outer", "Outer job")
    inner = Job("inner", "Inner job")
    trace = []

    def start(job, attempt):
        trace.append(job.key)
        if job is outer:
            return dispatch.launch(inner, attempt)
        return "nested receipt"

    dispatch = Dispatch(lambda *_: True, start)
    output = []
    # when
    thread = Thread(target=lambda: output.append(dispatch.launch(outer, 2)), daemon=True)
    thread.start()
    thread.join(2)
    # then
    assert not thread.is_alive()
    assert output == ["nested receipt"]
    assert trace == ["outer", "inner"]
