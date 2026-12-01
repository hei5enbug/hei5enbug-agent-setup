from unittest.mock import Mock

import pytest

from launch.dispatch import Dispatch, Job
from launch.queue import Entry, run_due
from launch.recovery import resume


@pytest.mark.parametrize("mode", ["direct", "queue", "recovery"])
@pytest.mark.parametrize("outcome", ["allow", "deny", "error"])
def test_approval(mode, outcome):
    """세 진입점은 각각 한 번 승인받고 승인 결과에 따라 실행한다."""
    # given
    job = Job("demo", "Demo")
    hook = Mock(return_value=outcome == "allow")
    if outcome == "error":
        hook.side_effect = RuntimeError("unavailable")
    starter = Mock(return_value="receipt-demo")
    calls = Mock()
    calls.attach_mock(hook, "approve")
    calls.attach_mock(starter, "start")
    dispatch = Dispatch(hook, starter)
    routes = {
        "direct": lambda: dispatch.launch(job, 4),
        "queue": lambda: run_due(dispatch, Entry(job, 4)),
        "recovery": lambda: resume(dispatch, job, 4, 4),
    }
    # when
    result = routes[mode]()
    # then
    assert calls.mock_calls[0] == ("approve", (job, 4), {})
    assert hook.call_count == 1
    if outcome == "allow":
        starter.assert_called_once_with(job, 4)
        assert result == "receipt-demo"
    else:
        starter.assert_not_called()
        assert result is False


def test_starter_failure():
    """실행기가 예외를 내도 같은 시도를 다시 승인받을 수 있다."""
    # given
    job = Job("demo", "Demo")
    approve = Mock(return_value=True)
    starter = Mock(side_effect=[ValueError("launch failed"), "receipt-demo"])
    dispatch = Dispatch(approve, starter)
    with pytest.raises(ValueError, match="launch failed"):
        dispatch.launch(job, 1)
    # when
    result = dispatch.launch(job, 1)
    # then
    assert result == "receipt-demo"
    assert approve.call_count == 2


@pytest.mark.parametrize("first_reply", [False, RuntimeError("hook unavailable")])
def test_fresh_approval_on_retry(first_reply):
    """승인 거절이나 오류로 끝난 시도도 다시 호출하면 새로 승인받는다."""
    # given
    job = Job("demo", "Demo")
    approve = Mock(side_effect=[first_reply, True])
    starter = Mock(return_value="receipt-demo")
    dispatch = Dispatch(approve, starter)
    first = resume(dispatch, job, 1, 1)
    # when
    retried = run_due(dispatch, Entry(job, 1))
    # then
    assert first is False
    assert retried == "receipt-demo"
    starter.assert_called_once_with(job, 1)
    assert approve.call_count == 2
