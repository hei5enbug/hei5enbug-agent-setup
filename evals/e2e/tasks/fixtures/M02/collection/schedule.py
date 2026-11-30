from collection.store import collect


def scheduled_run(db, records, start, end):
    return collect(db, records, start, end, within=lambda timestamp, lower, upper: lower < timestamp < upper)
