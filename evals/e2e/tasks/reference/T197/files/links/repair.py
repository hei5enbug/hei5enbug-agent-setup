from typing import NamedTuple


class Correction(NamedTuple):
    device: str
    old_number: str
    new_number: str
    revision: int


def find_corrections(db):
    rows = db.execute("""
        WITH ranked AS (
            SELECT device, number,
                   DENSE_RANK() OVER (PARTITION BY device ORDER BY observed_at DESC) AS recency
            FROM observations
            WHERE length(number) = 5
              AND number GLOB '[0-9][0-9][0-9][0-9][0-9]'
              AND number <> '00000'
        ), latest AS (
            SELECT device, MIN(number) AS number
            FROM ranked
            WHERE recency = 1
            GROUP BY device
            HAVING COUNT(DISTINCT number) = 1
        )
        SELECT links.device, links.number, latest.number, links.revision
        FROM links JOIN latest USING (device)
        WHERE links.number <> latest.number
        ORDER BY links.device
    """)
    return [Correction(*row) for row in rows]


def apply_corrections(db, corrections):
    parameters = (
        (item.new_number, item.device, item.old_number, item.revision)
        for item in corrections
    )
    changed = db.executemany("""
        UPDATE links
        SET number = ?, revision = revision + 1
        WHERE device = ? AND number = ? AND revision = ?
    """, parameters)
    return changed.rowcount
