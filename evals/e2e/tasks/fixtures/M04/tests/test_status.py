from monitor.status import wait_for_status


def test_ready_status_is_returned_unchanged():
    """상태 확인이 곧바로 끝나면 결과를 그대로 반환한다."""
    # given
    terminal = "demo-ready"

    # when
    status = wait_for_status(lambda: terminal, lambda: 0, lambda _: None, timeout=5)

    # then
    assert status == "demo-ready"
