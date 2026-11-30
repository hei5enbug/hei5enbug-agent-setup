from datetime import datetime


def collect(db, records, start, end):
    lower, upper = datetime.fromisoformat(start), datetime.fromisoformat(end)
    ids = []
    for record_id, timestamp, payload in records:
        if lower <= datetime.fromisoformat(timestamp) < upper:
            db.execute("INSERT OR IGNORE INTO collected VALUES (?, ?, ?)", (record_id, timestamp, payload))
            ids.append(record_id)
    return ids
