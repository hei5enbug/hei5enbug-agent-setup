CREATE TABLE decision (
    type TEXT NOT NULL,
    subject_json TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    status TEXT NOT NULL
);

CREATE TABLE run_record (
    batch_id TEXT PRIMARY KEY,
    input_hashes TEXT NOT NULL,
    input_list TEXT NOT NULL,
    approver TEXT NOT NULL
);
