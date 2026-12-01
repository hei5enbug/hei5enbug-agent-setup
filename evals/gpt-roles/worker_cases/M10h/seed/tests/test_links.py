import sqlite3
from contextlib import closing

from links.repair import Correction, find_corrections
from links.schema import initialize


def test_fresh_db():
    """새 저장소에서 현재 번호와 다른 관측 번호를 정정 대상으로 찾는다."""
    with closing(sqlite3.connect(":memory:")) as db:
        # given
        initialize(db)
        db.execute("INSERT INTO links (device, number) VALUES ('demo', '11111')")
        db.execute("INSERT INTO sightings VALUES ('demo', 7, '22222')")
        # when
        plan = find_corrections(db)
        # then
        assert plan == [Correction("demo", "11111", 0, "22222", 7)]
