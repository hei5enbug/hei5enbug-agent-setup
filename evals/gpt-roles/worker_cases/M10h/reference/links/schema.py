def initialize(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS links (
            device TEXT PRIMARY KEY,
            number TEXT NOT NULL,
            revision INTEGER NOT NULL DEFAULT 0
        )
    """)
    columns = {column[1] for column in db.execute("PRAGMA table_info(links)")}
    if "revision" not in columns:
        db.execute("ALTER TABLE links ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")
    db.execute("""
        CREATE TABLE IF NOT EXISTS sightings (
            device TEXT NOT NULL,
            seen_at INTEGER NOT NULL,
            number TEXT NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS history (
            device TEXT NOT NULL,
            old_number TEXT NOT NULL,
            new_number TEXT NOT NULL,
            revision INTEGER NOT NULL,
            PRIMARY KEY (device, revision)
        )
    """)
