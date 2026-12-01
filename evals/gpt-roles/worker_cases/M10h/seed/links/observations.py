def latest_readings(db):
    """Return tuples of (device, seen_at, number)."""
    return db.execute("""
        SELECT device, MAX(seen_at), number
        FROM sightings
        WHERE length(number) = 5
        GROUP BY device
    """).fetchall()
