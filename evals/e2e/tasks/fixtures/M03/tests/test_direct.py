from launch.direct import start_now


def test_direct_start_returns_runner_result():
    """승인된 직접 실행은 실행기가 돌려준 결과를 그대로 반환한다."""
    # given
    def runner(job, attempt):
        return f"{job}:{attempt}"

    # when
    result = start_now("demo-build", lambda *_: True, runner)

    # then
    assert result == "demo-build:manual"
