import sqlite3
from contextlib import closing

import pytest

from links.repair import apply_corrections, find_corrections
from links.schema import initialize


def test_plan_revalidated_after_other_writer(tmp_path):
    """다른 연결에서 리비전이나 최신 관측이 바뀌면 해당 계획만 건너뛴다."""
    with closing(sqlite3.connect(tmp_path / "demo.db")) as db, closing(
        sqlite3.connect(tmp_path / "demo.db")
    ) as other:
        # given
        initialize(db)
        devices = ("fresh", "changed", "ambiguous", "newer", "number", "revision")
        db.executemany("INSERT INTO links (device, number) VALUES (?, '11111')", [(x,) for x in devices])
        db.executemany("INSERT INTO sightings VALUES (?, 7, '22222')", [(x,) for x in devices])
        db.commit()
        plan = find_corrections(db)
        other.executemany("INSERT INTO sightings VALUES (?, ?, ?)", [
            ("changed", 8, "33333"), ("ambiguous", 7, "44444"), ("newer", 8, "22222"),
        ])
        other.execute("UPDATE links SET number = '99999', revision = 1 WHERE device = 'revision'")
        other.execute("UPDATE links SET number = '11111', revision = 2 WHERE device = 'revision'")
        other.execute("UPDATE links SET number = '88888' WHERE device = 'number'")
        other.commit()
        db.execute("BEGIN IMMEDIATE")
        # when
        changed = apply_corrections(db, plan)
        # then
        assert changed == 1
        assert db.execute("SELECT * FROM history").fetchall() == [("fresh", "11111", "22222", 1)]
        assert db.execute("SELECT device, number, revision FROM links ORDER BY device").fetchall() == [
            ("ambiguous", "11111", 0), ("changed", "11111", 0), ("fresh", "22222", 1),
            ("newer", "11111", 0), ("number", "88888", 0), ("revision", "11111", 2),
        ]


def test_history_failure_is_atomic():
    """두 번째 기록이 실패하면 첫 정정도 취소하고 호출자의 앞선 변경은 보존한다."""
    with closing(sqlite3.connect(":memory:")) as db:
        # given
        initialize(db)
        db.executemany("INSERT INTO links (device, number) VALUES (?, '11111')", [("a",), ("b",)])
        db.executemany("INSERT INTO sightings VALUES (?, 7, '22222')", [("a",), ("b",)])
        db.commit()
        db.execute("BEGIN")
        db.execute("INSERT INTO history VALUES ('b', '55555', '66666', 1)")
        plan = find_corrections(db)
        # when
        with pytest.raises(sqlite3.IntegrityError):
            apply_corrections(db, plan)
        # then
        assert db.in_transaction
        assert db.execute("SELECT * FROM links ORDER BY device").fetchall() == [
            ("a", "11111", 0), ("b", "11111", 0),
        ]
        assert db.execute("SELECT * FROM history").fetchall() == [("b", "55555", "66666", 1)]


def test_replaying_applied_plan():
    """같은 계획을 다시 적용해도 정정이나 기록을 추가하지 않는다."""
    with closing(sqlite3.connect(":memory:")) as db:
        # given
        initialize(db)
        db.execute("INSERT INTO links (device, number) VALUES ('demo', '11111')")
        db.execute("INSERT INTO sightings VALUES ('demo', 7, '22222')")
        plan = find_corrections(db)
        apply_corrections(db, plan)
        # when
        changed = apply_corrections(db, plan)
        # then
        assert changed == 0
        assert db.in_transaction
        assert db.execute("SELECT * FROM history").fetchall() == [("demo", "11111", "22222", 1)]
