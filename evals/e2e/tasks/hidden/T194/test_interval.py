import sqlite3

import pytest

from collection.replay import manual_replay
from collection.schedule import scheduled_run


@pytest.mark.parametrize("run", [scheduled_run, manual_replay])
def test_equivalent_offsets_and_replays(run):
    """두 진입점은 시작 시각을 포함하고 종료 시각은 제외하며 재실행해도 같은 행을 남긴다."""
    # given
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE collected (id TEXT PRIMARY KEY, observed_at TEXT, payload TEXT)")
    records = [
        ("demo-before", "2026-01-15T01:59:59+01:00", "before start"),
        ("demo-end", "2026-01-15T01:00:00-01:00", "at end"),
        ("demo-inside", "2026-01-15T01:59:59.999999+00:00", "before end"),
        ("demo-start", "2026-01-15T02:00:00+01:00", "at start"),
        ("demo-start-utc", "2026-01-15T01:00:00+00:00", "at start in UTC"),
    ]
    start, end = "2026-01-15T01:00:00+00:00", "2026-01-15T02:00:00+00:00"

    # when
    receipts = [run(db, records, start, end) for _ in range(2)]

    # then
    assert receipts == [["demo-inside", "demo-start", "demo-start-utc"]] * 2
    assert db.execute("SELECT * FROM collected ORDER BY id").fetchall() == [
        ("demo-inside", "2026-01-15T01:59:59.999999+00:00", "before end"),
        ("demo-start", "2026-01-15T02:00:00+01:00", "at start"),
        ("demo-start-utc", "2026-01-15T01:00:00+00:00", "at start in UTC"),
    ]
