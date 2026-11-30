import sqlite3

import pytest

from links.schema import create_schema


@pytest.fixture
def store(tmp_path):
    path = tmp_path / "demo.db"
    with sqlite3.connect(path) as db:
        create_schema(db)
        db.executemany("INSERT INTO links VALUES (?, ?, ?)", [
            ("demo-05", "50505", 2),
            ("demo-02", "20202", 9),
            ("demo-04", "40404", 6),
            ("demo-01", "10101", 3),
            ("demo-03", "30303", 1),
        ])
        db.executemany("INSERT INTO observations VALUES (?, ?, ?)", [
            ("demo-01", "11110", 10),
            ("demo-01", "11111", 20),
            ("demo-01", "00000", 30),
            ("demo-02", "22222", 20),
            ("demo-02", "22223", 20),
            ("demo-03", "30303", 10),
            ("demo-04", "44444", 20),
            ("demo-06", "66666", 20),
        ])
    db.close()
    return path
