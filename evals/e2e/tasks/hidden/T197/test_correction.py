import sqlite3
from contextlib import closing

import pytest

from links.repair import Correction, apply_corrections


@pytest.fixture
def corrections():
    return [Correction("demo-01", "10101", "11111", 3), Correction("demo-04", "40404", "44444", 6)]


def test_applies_and_replays_plan_without_changing_other_links(store, corrections):
    """정정 계획은 대상 행만 한 번 변경하고 같은 계획을 다시 적용해도 추가 쓰기가 없다."""
    with closing(sqlite3.connect(store)) as db:
        # given
        before = db.total_changes

        # when
        counts = [apply_corrections(db, corrections) for _ in range(2)]

        # then
        assert counts == [2, 0]
        assert db.total_changes - before == 2
        assert db.execute("SELECT * FROM links ORDER BY device").fetchall() == [
            ("demo-01", "11111", 4),
            ("demo-02", "20202", 9),
            ("demo-03", "30303", 1),
            ("demo-04", "44444", 7),
            ("demo-05", "50505", 2),
        ]


@pytest.mark.parametrize(("new_number", "revision"), [("55555", 4), ("10101", 4), ("55555", 3)])
def test_stale_plan_preserves_a_newer_write_and_caller_transaction(store, corrections, new_number, revision):
    """조사 뒤 갱신된 연결은 건너뛰고 정정은 호출자의 트랜잭션 안에 남긴다."""
    with closing(sqlite3.connect(store)) as db, closing(sqlite3.connect(store)) as other:
        # given
        with other:
            other.execute("UPDATE links SET number = ?, revision = ? WHERE device = 'demo-01'", (new_number, revision))

        # when
        changed = apply_corrections(db, corrections)

        # then
        assert changed == 1
        assert db.execute("SELECT * FROM links WHERE device = 'demo-01'").fetchone() == ("demo-01", new_number, revision)
        assert db.execute("SELECT * FROM links WHERE device = 'demo-04'").fetchone() == ("demo-04", "44444", 7)
        assert other.execute("SELECT * FROM links WHERE device = 'demo-04'").fetchone() == ("demo-04", "40404", 6)
