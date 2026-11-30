import sqlite3
from contextlib import closing

from links.repair import Correction, find_corrections


def test_query_returns_only_unambiguous_changes(store):
    """읽기 전용 조회는 유효한 최신 번호가 하나로 정해진 기존 연결만 정렬해 반환한다."""
    with closing(sqlite3.connect(f"{store.as_uri()}?mode=ro", uri=True)) as db:
        # given
        statements = []
        db.set_trace_callback(statements.append)

        # when
        corrections = find_corrections(db)

        # then
        assert corrections == [
            Correction("demo-01", "10101", "11111", 3),
            Correction("demo-04", "40404", "44444", 6),
        ]
        assert statements


def test_identical_observations_agree_and_non_ascii_numbers_are_invalid(store):
    """최신 관측에서 번호가 같으면 하나로 보고 ASCII 숫자 형식이 아닌 번호는 건너뛴다."""
    with closing(sqlite3.connect(store)) as db:
        # given
        db.executemany("INSERT INTO observations VALUES (?, ?, ?)", [
            ("demo-04", "44445", 30),
            ("demo-04", "44445", 30),
            ("demo-04", "１２３４５", 40),
            ("demo-04", "4444x", 50),
            ("demo-04", "444444", 60),
            ("demo-04", " 44445", 70),
        ])
        db.execute("PRAGMA query_only = ON")

        # when
        corrections = find_corrections(db)

        # then
        assert corrections == [
            Correction("demo-01", "10101", "11111", 3),
            Correction("demo-04", "40404", "44445", 6),
        ]
