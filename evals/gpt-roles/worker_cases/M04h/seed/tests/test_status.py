from monitor.recovery import restore
from monitor.status import SourceUnavailable


def test_ready_from_backup():
    """주 읽기 경로를 사용할 수 없으면 보조 경로의 상태를 반환한다."""
    # given
    def missing(_):
        raise SourceUnavailable("primary unavailable")

    # when
    result = restore(missing, lambda _: "ready", 5, lambda: 0, lambda _: None)
    # then
    assert result == "ready"
