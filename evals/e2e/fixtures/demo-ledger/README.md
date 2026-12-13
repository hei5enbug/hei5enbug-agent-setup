# Demo ledger

Apply the SQL migrations in filename order to an SQLite database. `run_record` has one row per batch and stores
JSON for its input names and hashes. `decision` uses `type` to distinguish kinds of audit decisions. Its JSON
records are for the audit log. The retry scheduler reads run rows directly.

`settings.toml` provides defaults for local commands. The importer and exporter use Python's standard library.
