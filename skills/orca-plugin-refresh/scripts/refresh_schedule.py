from __future__ import annotations

from datetime import datetime, timedelta

FIELD_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
SEARCH_DAYS = 366 * 8


def field_values(text: str, low: int, high: int) -> frozenset[int]:
    """The numbers one cron field allows; raises ValueError for a form it does not know."""
    values: set[int] = set()
    for part in text.split(","):
        span, slash, step_text = part.partition("/")
        step = int(step_text) if slash else 1
        first_text, dash, last_text = span.partition("-")
        first = low if span == "*" else int(first_text)
        last = int(last_text) if dash else high if span == "*" or slash else first
        if step < 1 or not low <= first <= last <= high:
            raise ValueError(f"cron field out of range: {text}")
        values.update(range(first, last + 1, step))
    return frozenset(values)


def next_match(expression: str, after: datetime) -> datetime | None:
    """The first minute after `after` that a five-field cron expression matches, or None when there is none in eight years.

    A day matches either day field when both are restricted, as cron does. A minute that the local clock skips when daylight
    saving time starts never comes, so it is passed over. Raises ValueError for an unreadable expression."""
    fields = expression.split()
    if len(fields) != len(FIELD_RANGES):
        raise ValueError("a cron expression has five fields")
    minutes, hours, days, months, weekdays = (field_values(text, *limits) for text, limits in zip(fields, FIELD_RANGES))
    weekdays = frozenset(value % 7 for value in weekdays)
    either = not fields[2].startswith("*") and not fields[4].startswith("*")
    start = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
    for offset in range(SEARCH_DAYS + 1):
        day = start.date() + timedelta(days=offset)
        by_date, by_weekday = day.day in days, day.isoweekday() % 7 in weekdays
        if day.month not in months or not ((by_date or by_weekday) if either else (by_date and by_weekday)):
            continue
        for hour in sorted(hours):
            for minute in sorted(minutes):
                moment = datetime(day.year, day.month, day.day, hour, minute)
                if moment >= start and datetime.fromtimestamp(moment.timestamp()) == moment:
                    return moment
    return None


def one_time_due(arguments: dict, created: float) -> float:
    """When a schedule's last run is over: the end of the first matching minute after `created` for a one-time schedule,
    infinity for a recurring or unreadable one. Claude Code reads the expression in local time and deletes a one-time
    schedule once it ran."""
    expression = arguments.get("cron")
    if arguments.get("recurring") is not False or not isinstance(expression, str):
        return float("inf")
    try:
        moment = next_match(expression, datetime.fromtimestamp(created))
    except ValueError:
        return float("inf")
    return float("inf") if moment is None else moment.timestamp() + 60
