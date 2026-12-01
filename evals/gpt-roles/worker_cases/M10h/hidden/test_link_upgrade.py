import sqlite3
from contextlib import closing

from links.repair import Correction, find_corrections
from links.schema import initialize


def test_upgrade_preserves_caller_transaction():
    """기존 행을 보존하며 리비전을 추가하고 호출자가 초기화를 되돌릴 수 있다."""
    with closing(sqlite3.connect(":memory:")) as db:
        # given
        db.execute("CREATE TABLE links (device TEXT PRIMARY KEY, number TEXT NOT NULL)")
        db.execute("INSERT INTO links VALUES ('demo', '11111')")
        db.commit()
        db.execute("BEGIN")
        db.execute("INSERT INTO links VALUES ('extra', '33333')")
        initialize(db)
        db.execute("UPDATE links SET revision = 2 WHERE device = 'demo'")
        # when
        initialize(db)
        # then
        assert db.in_transaction
        assert db.execute("SELECT * FROM links ORDER BY device").fetchall() == [
            ("demo", "11111", 2), ("extra", "33333", 0),
        ]
        db.rollback()
        assert db.execute("SELECT * FROM links").fetchall() == [("demo", "11111")]
        assert db.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall() == [("links",)]


def test_latest_valid_readings():
    """읽기 전용 조회에서 유효한 최신 시각이 하나의 번호를 가리킬 때만 보고한다."""
    with closing(sqlite3.connect(":memory:")) as db:
        # given
        initialize(db)
        db.executemany("INSERT INTO links (device, number) VALUES (?, '11111')",
                       [(item,) for item in ("zeta", "tie", "same", "alpha")])
        db.executemany("INSERT INTO sightings VALUES (?, ?, ?)", [
            ("zeta", 4, "55555"), ("zeta", 5, "22222"), ("zeta", 5, "22222"),
            ("zeta", 6, "１２３４５"), ("zeta", 7, "1234x"), ("zeta", 8, "00000"),
            ("zeta", 9, "55555\x00suffix"), ("tie", 3, "66666"),
            ("tie", 4, "22222"), ("tie", 4, "33333"), ("same", 9, "11111"),
            ("alpha", 8, "44444"), ("unlinked", 4, "77777"),
        ])
        db.commit()
        db.execute("PRAGMA query_only = ON")
        # when
        plan = find_corrections(db)
        # then
        assert plan == [
            Correction("alpha", "11111", 0, "44444", 8),
            Correction("zeta", "11111", 0, "22222", 5),
        ]
        assert not db.in_transaction
