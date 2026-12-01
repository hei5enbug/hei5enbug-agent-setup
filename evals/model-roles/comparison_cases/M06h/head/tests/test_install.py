from contextlib import nullcontext
from unittest.mock import Mock

from install import install
from inventory import active_jobs, scan
from receipt import Reply


def test_busy_inventory():
    """각 샤드의 실행 중인 작업을 중복 없이 보여준다."""
    # given
    replies = {
        "north": Reply(0, "# inventory\nrunning\tdemo\nqueued\tlater"),
        "south": Reply(0, "done\tprior\nrunning\tdemo"),
    }
    # when
    jobs = active_jobs(scan("demo", ("north", "south"), lambda _, shard: replies[shard]))
    # then
    assert jobs == ("demo",)


def test_idle_install():
    """풀에 실행 중인 작업이 없으면 이미 대상 버전인 슬롯을 건너뛴다."""
    # given
    selected = Mock()
    selected.name = "selected"
    selected.current.return_value = "r1"
    current = Mock()
    current.current.return_value = "r2"
    emitted = []
    # when
    receipt = install("demo", ("north",), lambda *_: Reply(0, ""), [current, selected],
                      "r2", lambda _: nullcontext(), emitted.append)
    # then
    assert receipt.state == "installed"
    assert receipt.changed_slots == ("selected",)
    current.activate.assert_not_called()
    selected.activate.assert_called_once_with("r2")
    assert [notice.level for notice in emitted] == ["info"]
