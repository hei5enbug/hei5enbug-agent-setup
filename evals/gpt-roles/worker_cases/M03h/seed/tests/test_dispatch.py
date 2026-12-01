from launch.dispatch import Dispatch, Job
from launch.queue import Entry, run_due
from launch.recovery import resume


def test_inactive():
    """취소하거나 이미 지난 시도는 실행하지 않는다."""
    # given
    dispatch = Dispatch(lambda *_: True, lambda *_: True)
    job = Job("demo", "Demo")
    # when
    results = (run_due(dispatch, Entry(job, 2, cancelled=True)), resume(dispatch, job, 2, 3))
    # then
    assert results == (False, False)
