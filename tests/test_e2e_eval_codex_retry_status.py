"""A Codex run that times out while the app-server waits to retry a model request is rerun, not graded."""

from types import SimpleNamespace

import pytest

from evals.e2e.harness import codex_host, runner
from evals.e2e.harness.config import STATUS_COMPLETE, STATUS_INFRA_FAILED, STATUS_TIMED_OUT

RETRY = {"type": "server.error", "will_retry": True, "message": "Server overloaded", "error_kind": "serverOverloaded", "at": 1000.0}
FINAL = {"type": "server.error", "will_retry": False, "message": "Server overloaded", "error_kind": "serverOverloaded"}


@pytest.mark.parametrize(("stream", "timed_out", "expected"), [
    pytest.param([RETRY], True, STATUS_INFRA_FAILED, id="재시도 대기 중 시간 초과"),
    pytest.param([], True, STATUS_TIMED_OUT, id="오류 알림 없는 시간 초과"),
    pytest.param([FINAL], True, STATUS_TIMED_OUT, id="재시도 없는 오류 뒤 시간 초과"),
    pytest.param([RETRY, {"type": "turn.completed"}], False, STATUS_COMPLETE, id="재시도 뒤 완료"),
])
def test_재시도를_기다리다_끊긴_실행만_인프라_실패로_다시_돌린다(stream, timed_out, expected):
    """서버가 재시도를 예고한 채 마감에 걸린 실행만 인프라 실패가 되고, 나머지 판정은 그대로다."""
    # Given
    state = codex_host.stream_state(stream)
    proc = SimpleNamespace(timed_out=timed_out, interrupted=False)

    # When
    status = runner.codex_status(state["completed"], state, proc)

    # Then
    assert status == expected
    assert (state["server_retry"] is not None) == (stream[:1] == [RETRY])


@pytest.mark.parametrize(("last_event_at", "expected"), [
    pytest.param(1001.0, STATUS_INFRA_FAILED, id="예고 직후 멈춤"),
    pytest.param(1200.0, STATUS_TIMED_OUT, id="재시도 성공 뒤 다른 이유로 시간 초과"),
])
def test_재시도가_성공한_뒤의_시간_초과는_다시_돌리지_않는다(last_event_at, expected):
    """재시도 예고 뒤 rollout에 새 사건이 있으면 재시도가 성공한 것이므로, 그 뒤의 시간 초과는 품질 결과로 남는다."""
    # Given
    state = codex_host.stream_state([RETRY])
    proc = SimpleNamespace(timed_out=True, interrupted=False)

    # When
    status = runner.codex_status(False, state, proc, last_event_at)

    # Then
    assert status == expected
