def collect(db, records, start, end, *, within):
    ids = []
    for record_id, timestamp, payload in records:
        if within(timestamp, start, end):
            db.execute("INSERT OR IGNORE INTO collected VALUES (?, ?, ?)", (record_id, timestamp, payload))
            ids.append(record_id)
    return ids
