def create_schema(db):
    db.executescript("""
        CREATE TABLE links (
            device TEXT PRIMARY KEY,
            number TEXT NOT NULL,
            revision INTEGER NOT NULL
        );
        CREATE TABLE observations (
            device TEXT NOT NULL,
            number TEXT NOT NULL,
            observed_at INTEGER NOT NULL
        );
    """)
