-- Layer 2a: append-only calculations derived exclusively from L1b.
-- A run is immutable after publication; rerunning the same inputs creates a
-- new run_id and preserves the old result for auditability.
CREATE TABLE IF NOT EXISTS l2_compute_run (
    run_id                         TEXT PRIMARY KEY,
    layer                          TEXT NOT NULL CHECK (layer = 'l2a'),
    status                         TEXT NOT NULL CHECK (status IN ('complete', 'failed')),
    formula_registry_version       TEXT NOT NULL,
    l1b_schema_fingerprint         TEXT NOT NULL,
    selected_input_fingerprint     TEXT NOT NULL,
    selected_input_row_count       INTEGER NOT NULL CHECK (selected_input_row_count >= 0),
    indicator_row_count            INTEGER NOT NULL CHECK (indicator_row_count >= 0),
    blocked_row_count              INTEGER NOT NULL CHECK (blocked_row_count >= 0),
    started_at                     TEXT NOT NULL,
    finished_at                    TEXT,
    error_code                     TEXT,
    error_message                  TEXT,
    metadata_json                  TEXT NOT NULL CHECK (json_valid(metadata_json))
) STRICT;

CREATE TABLE IF NOT EXISTS l2_indicator_value (
    run_id                  TEXT NOT NULL,
    corp_code               TEXT NOT NULL,
    bsns_year               TEXT NOT NULL,
    reprt_code              TEXT NOT NULL,
    indicator_code          TEXT NOT NULL,
    basis                   TEXT NOT NULL CHECK (basis IN ('annual', 'quarter')),
    value_text              TEXT,
    status                  TEXT NOT NULL CHECK (status IN ('ok', 'missing', 'not_applicable', 'invalid_input')),
    reason_code             TEXT,
    input_refs_json         TEXT NOT NULL CHECK (json_valid(input_refs_json)),
    input_fingerprint       TEXT NOT NULL,
    provenance_json         TEXT NOT NULL CHECK (json_valid(provenance_json)),
    PRIMARY KEY (run_id, corp_code, bsns_year, reprt_code, indicator_code, basis),
    FOREIGN KEY (run_id) REFERENCES l2_compute_run(run_id)
) STRICT;

CREATE TABLE IF NOT EXISTS l2_blocked_report (
    run_id                  TEXT NOT NULL,
    corp_code               TEXT NOT NULL,
    bsns_year               TEXT NOT NULL,
    reprt_code              TEXT NOT NULL,
    indicator_code          TEXT NOT NULL,
    eligibility             TEXT NOT NULL,
    reason_code             TEXT NOT NULL,
    evidence_json           TEXT NOT NULL CHECK (json_valid(evidence_json)),
    input_refs_json         TEXT NOT NULL CHECK (json_valid(input_refs_json)),
    input_fingerprint       TEXT NOT NULL,
    PRIMARY KEY (run_id, corp_code, bsns_year, reprt_code, indicator_code),
    FOREIGN KEY (run_id) REFERENCES l2_compute_run(run_id)
) STRICT;

CREATE INDEX IF NOT EXISTS ix_l2_indicator_lookup
    ON l2_indicator_value (corp_code, bsns_year, indicator_code, reprt_code);
CREATE INDEX IF NOT EXISTS ix_l2_blocked_lookup
    ON l2_blocked_report (corp_code, bsns_year, indicator_code, reprt_code);
