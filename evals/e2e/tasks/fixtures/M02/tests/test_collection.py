import sqlite3

from collection.replay import manual_replay
from collection.schedule import scheduled_run


def test_both_entries_keep_public_shape():
    """두 진입점 모두 수집한 ID와 기존 저장 형식을 유지한다."""
    # given
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE collected (id TEXT PRIMARY KEY, observed_at TEXT, payload TEXT)")
    record = ("demo-middle", "2026-01-15T01:30:00+00:00", "sample")
    start, end = "2026-01-15T01:00:00+00:00", "2026-01-15T02:00:00+00:00"

    # when
    results = [run(db, [record], start, end) for run in (scheduled_run, manual_replay)]

    # then
    assert results == [["demo-middle"], ["demo-middle"]]
    assert db.execute("SELECT * FROM collected").fetchall() == [record]
