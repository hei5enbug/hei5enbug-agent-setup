import sqlite3

from links.repair import apply_corrections, find_corrections
from links.schema import create_schema


def test_empty_store_needs_no_writes():
    """빈 저장소에서 정정할 연결과 변경 행 수는 모두 0이다."""
    # given
    db = sqlite3.connect(":memory:")
    create_schema(db)

    # when
    changed = apply_corrections(db, find_corrections(db))

    # then
    assert changed == 0
