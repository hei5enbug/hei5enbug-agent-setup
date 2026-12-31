from __future__ import annotations

import time
from datetime import datetime

import pytest

from test_orca_plugin_refresh import assistant_record, tool_use, turn_end, user_record, write_records

import refresh_host_record

LONG_AGO = datetime(2001, 2, 1, 12, 0)


def cron_turn(created: datetime, **arguments) -> list[dict]:
    record = {**assistant_record(tool_use("CronCreate", prompt="demo", **arguments)), "timestamp": created.astimezone().isoformat()}
    return [user_record("질문"), record, turn_end()]


def state(tmp_path, records) -> str | None:
    path = tmp_path / "session.jsonl"
    write_records(path, records)
    return refresh_host_record.record_state("claude", str(path))


@pytest.mark.parametrize(("arguments", "created", "expected"), [
    ({"cron": "0 9 1 3 *", "recurring": False}, LONG_AGO, "idle"),
    ({"cron": "0 9 1 3 *", "recurring": False}, None, None),
    ({"cron": "61 9 1 3 *", "recurring": False}, LONG_AGO, None),
    ({"cron": "0 9 30 2 *", "recurring": False}, LONG_AGO, None),
    ({"cron": "0 9 * *", "recurring": False}, LONG_AGO, None),
    ({"recurring": False}, LONG_AGO, None),
    ({"cron": "0 9 1 3 *"}, LONG_AGO, None),
    ({"cron": "0 9 1 3 *", "recurring": True}, LONG_AGO, None),
])
def test_시각이_지난_일회성_예약만_끝난_것으로_본다(tmp_path, arguments, created, expected):
    # given
    records = cron_turn(created or datetime.now(), **arguments)
    # when
    found = state(tmp_path, records)
    # then
    assert found == expected


def test_읽는_꼬리보다_앞에_있는_일회성_예약도_같은_규칙으로_본다(tmp_path, monkeypatch):
    # given
    monkeypatch.setattr(refresh_host_record, "TRANSCRIPT_TAIL_BYTES", 600)
    later = [user_record("x" * 400), assistant_record(), turn_end()]
    # when
    past = state(tmp_path, [*cron_turn(LONG_AGO, cron="0 9 1 3 *", recurring=False), *later])
    (tmp_path / "session.jsonl").unlink()
    refresh_host_record.EARLIER_SCANS.clear()
    coming = state(tmp_path, [*cron_turn(datetime.now(), cron="0 9 1 3 *", recurring=False), *later])
    # then
    assert (past, coming) == ("idle", None)


@pytest.mark.parametrize(("expression", "after", "expected"), [
    ("30 14 28 2 *", datetime(2026, 2, 1, 9, 0), datetime(2026, 2, 28, 14, 30)),
    ("30 14 28 2 *", datetime(2026, 2, 28, 14, 30, 5), datetime(2027, 2, 28, 14, 30)),
    ("0,20,40 9 * * *", datetime(2026, 2, 1, 9, 21), datetime(2026, 2, 1, 9, 40)),
    ("*/15 9-10 * * *", datetime(2026, 2, 1, 9, 46), datetime(2026, 2, 1, 10, 0)),
    ("10-30/10 * * * *", datetime(2026, 2, 1, 9, 31), datetime(2026, 2, 1, 10, 10)),
    ("0 9 * * 7", datetime(2026, 2, 2, 0, 0), datetime(2026, 2, 8, 9, 0)),
    ("0 9 13 * 5", datetime(2026, 2, 1, 0, 0), datetime(2026, 2, 6, 9, 0)),
    ("0 9 29 2 *", datetime(2026, 3, 1, 0, 0), datetime(2028, 2, 29, 9, 0)),
])
def test_다음에_맞는_분은_목록_범위_간격_일요일_7과_날짜_요일_둘_다_쓴_식을_따른다(expression, after, expected):
    # given
    import refresh_schedule
    # when
    found = refresh_schedule.next_match(expression, after)
    # then
    assert found == expected


def test_서머타임으로_건너뛰는_시각은_다음에_실제로_오는_날로_본다(monkeypatch):
    # given
    import refresh_schedule

    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        # when
        found = refresh_schedule.next_match("30 2 * * *", datetime(2027, 3, 13, 3, 0))
    finally:
        monkeypatch.undo()
        time.tzset()
    # then
    assert found == datetime(2027, 3, 15, 2, 30)
