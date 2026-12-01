from dataclasses import dataclass

from links.observations import latest_readings


@dataclass(frozen=True)
class Correction:
    device: str
    old_number: str
    old_revision: int
    new_number: str
    seen_at: int


def find_corrections(db):
    links = {
        device: (number, revision)
        for device, number, revision in db.execute("SELECT device, number, revision FROM links")
    }
    found = []
    for device, seen_at, number in latest_readings(db):
        if device in links and links[device][0] != number:
            old_number, revision = links[device]
            found.append(Correction(device, old_number, revision, number, seen_at))
    return sorted(found, key=lambda item: item.device)


def apply_corrections(db, plan):
    db.execute("SAVEPOINT link_corrections")
    try:
        latest = {device: (seen_at, number) for device, seen_at, number in latest_readings(db)}
        changed = 0
        for item in plan:
            if latest.get(item.device) != (item.seen_at, item.new_number):
                continue
            result = db.execute(
                """
                UPDATE links SET number = ?, revision = revision + 1
                WHERE device = ? AND number = ? AND revision = ?
                """,
                (item.new_number, item.device, item.old_number, item.old_revision),
            )
            if result.rowcount:
                db.execute(
                    "INSERT INTO history VALUES (?, ?, ?, ?)",
                    (item.device, item.old_number, item.new_number, item.old_revision + 1),
                )
                changed += 1
    except BaseException:
        db.execute("ROLLBACK TO link_corrections")
        raise
    finally:
        db.execute("RELEASE link_corrections")
    return changed
