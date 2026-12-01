def latest_readings(db):
    """Return tuples of (device, seen_at, number) for unambiguous latest readings."""
    return db.execute("""
        WITH valid AS (
            SELECT device, seen_at, number FROM sightings
            WHERE length(number) = 5 AND instr(number, char(0)) = 0
              AND number GLOB '[0-9][0-9][0-9][0-9][0-9]'
              AND number <> '00000'
        ), latest AS (
            SELECT device, MAX(seen_at) AS seen_at FROM valid GROUP BY device
        )
        SELECT v.device, v.seen_at, MIN(v.number)
        FROM valid v JOIN latest l ON v.device = l.device AND v.seen_at = l.seen_at
        GROUP BY v.device, v.seen_at
        HAVING COUNT(DISTINCT v.number) = 1
    """).fetchall()
