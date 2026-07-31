-- 0001_initial.sql
-- Full schema for the dart-screener storage foundation.
-- Adapts design-advisory §3 with raw_response replaced by raw_file (plan D7):
-- payload bytes live as files under data/l1_raw/; this table stores provenance,
-- the file path, and sha256 over the UNCOMPRESSED bytes.
--
-- Conventions:
-- - All tables STRICT; amounts are canonical Decimal TEXT (SQLite has no decimal).
-- - Timestamps are ISO-8601 TEXT (UTC, e.g. 2026-07-30T12:34:56.789Z).
-- - raw_file is immutable: BEFORE UPDATE/DELETE triggers forbid mutation.

-- Migration bookkeeping. Created by the first migration; the runner inserts one
-- row per applied file (version + sha256 of file bytes) in the same transaction.
CREATE TABLE schema_migration (
    version     TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    sha256      TEXT NOT NULL,
    applied_at  TEXT NOT NULL
) STRICT;

-- Persistent per-source daily API budget (KST dates), DART hard limit 20k/day.
CREATE TABLE api_quota_day (
    source          TEXT NOT NULL CHECK (source IN ('dart', 'market')),
    quota_date      TEXT NOT NULL,                  -- KST calendar date YYYY-MM-DD
    reserved_calls  INTEGER NOT NULL DEFAULT 0 CHECK (reserved_calls >= 0),
    hard_limit      INTEGER NOT NULL CHECK (hard_limit > 0),
    PRIMARY KEY (source, quota_date)
) STRICT;

-- One row per ingestion batch/process run (corplist pull, bootstrap loop, ...).
CREATE TABLE ingestion_run (
    id          INTEGER PRIMARY KEY,
    source      TEXT NOT NULL CHECK (source IN ('dart', 'market')),
    kind        TEXT NOT NULL,                      -- e.g. corplist, company, financials, filings, snapshot, ohlcv
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    outcome     TEXT,                               -- complete | failed | quota_exhausted
    detail_json TEXT
) STRICT;

-- L1a: raw response file registry. Payload bytes are on disk; sha256 is over
-- the original (pre-compression) bytes. request_json is the sanitized request
-- params (API key removed). Immutable via triggers below.
CREATE TABLE raw_file (
    id                  INTEGER PRIMARY KEY,
    ingestion_run_id    INTEGER NOT NULL REFERENCES ingestion_run (id),
    source              TEXT NOT NULL CHECK (source IN ('dart', 'market')),
    endpoint            TEXT NOT NULL,
    request_fingerprint TEXT NOT NULL,
    revision_token      TEXT,                       -- e.g. rcept_no; bypasses cache when new
    request_json        TEXT NOT NULL,              -- sanitized params; crtfc_key never stored
    requested_at        TEXT NOT NULL,
    received_at         TEXT NOT NULL,
    http_status         INTEGER NOT NULL,
    vendor_status       TEXT,                       -- DART envelope status (000/013/020/...)
    vendor_message      TEXT,
    storage_codec       TEXT NOT NULL CHECK (storage_codec IN ('identity', 'gzip')),
    file_path           TEXT NOT NULL,
    payload_sha256      TEXT NOT NULL
) STRICT;

CREATE TRIGGER raw_file_no_update
BEFORE UPDATE ON raw_file
BEGIN
    SELECT RAISE (ABORT, 'raw_file is immutable: UPDATE forbidden');
END;

CREATE TRIGGER raw_file_no_delete
BEFORE DELETE ON raw_file
BEGIN
    SELECT RAISE (ABORT, 'raw_file is immutable: DELETE forbidden');
END;

-- L1b: one normalization attempt per raw file + normalizer version (append-only;
-- renormalization uses a new normalizer_version, never updates the old run).
CREATE TABLE normalization_run (
    id                 INTEGER PRIMARY KEY,
    raw_file_id        INTEGER NOT NULL REFERENCES raw_file (id),
    normalizer_version TEXT NOT NULL,
    outcome            TEXT NOT NULL CHECK (outcome IN ('data', 'no_data', 'error')),
    detail_json        TEXT,
    started_at         TEXT NOT NULL,
    finished_at        TEXT,
    UNIQUE (raw_file_id, normalizer_version)
) STRICT;

-- A legal entity reporting to DART. corp_code is the DART 8-char code.
CREATE TABLE corporation (
    id         INTEGER PRIMARY KEY,
    corp_code  TEXT NOT NULL UNIQUE CHECK (length(corp_code) = 8),
    corp_name  TEXT NOT NULL,
    created_at TEXT NOT NULL
) STRICT;

-- Latest-known profile from DART company.json (one row per corporation).
-- industry_code = induty_code (KSIC); fiscal_month = acc_mt (결산월).
CREATE TABLE corporation_profile (
    corporation_id INTEGER PRIMARY KEY REFERENCES corporation (id),
    corp_class     TEXT,                            -- Y(유가) K(코스닥) N(코넥스) E(기타)
    industry_code  TEXT,
    fiscal_month   INTEGER CHECK (fiscal_month BETWEEN 1 AND 12),
    updated_at     TEXT NOT NULL
) STRICT;

-- A traded share class. Kept separate from corporation: preferred shares and
-- multiple share classes of one corporation are distinct securities.
-- corporation_id is NULL for securities not yet linked (e.g. new listings
-- discovered via market snapshots).
CREATE TABLE security (
    id                 INTEGER PRIMARY KEY,
    corporation_id     INTEGER REFERENCES corporation (id),
    stock_code         TEXT NOT NULL UNIQUE,        -- 6-char KRX code
    security_name      TEXT NOT NULL,
    market             TEXT,                        -- KOSPI | KOSDAQ | ...
    listed_shares_text TEXT,                        -- latest snapshot value; history in market_observation
    created_at         TEXT NOT NULL
) STRICT;

-- A DART filing (접수). Append-only by receipt_no: amendments insert new rows,
-- never update. statement_scope records the CFS/OFS scope finally chosen for
-- this filing's financials (CFS first, OFS only on 013 fallback; never mixed).
CREATE TABLE filing (
    id                INTEGER PRIMARY KEY,
    corporation_id    INTEGER NOT NULL REFERENCES corporation (id),
    receipt_no        TEXT NOT NULL UNIQUE,         -- rcept_no
    business_year     TEXT NOT NULL,                -- bsns_year label (not a period; see report_period)
    report_code       TEXT NOT NULL CHECK (report_code IN ('11013', '11012', '11014', '11011')),
    report_name       TEXT,
    statement_scope   TEXT CHECK (statement_scope IN ('CFS', 'OFS')),
    accepted_at       TEXT,                         -- rcept_dt
    is_amendment      INTEGER NOT NULL DEFAULT 0 CHECK (is_amendment IN (0, 1)),
    amends_receipt_no TEXT,                         -- heuristic link to the amended filing, NULL if unknown
    created_at        TEXT NOT NULL
) STRICT;

-- One column of one statement within a filing. The DART response emits
-- thstrm/frmtrm/bfefrmtrm (+ thstrm_add) columns with different semantics;
-- each becomes a separate report_period row so meaning is never lost.
-- value_semantics: BS=instant; IS/CF thstrm_amount=quarter (분기보고서) or
-- annual (사업보고서); thstrm_add_amount=ytd; comparative columns keep their
-- own periods via period_role='comparative'.
CREATE TABLE report_period (
    id              INTEGER PRIMARY KEY,
    filing_id       INTEGER NOT NULL REFERENCES filing (id),
    statement_kind  TEXT NOT NULL,                  -- BS | IS | CIS | CF | SCE (sj_div)
    source_column   TEXT NOT NULL,                  -- thstrm_amount | thstrm_add_amount | frmtrm_amount | ...
    period_role     TEXT NOT NULL,                  -- current | comparative
    value_semantics TEXT NOT NULL CHECK (value_semantics IN ('instant', 'quarter', 'ytd', 'annual', 'unknown')),
    period_start    TEXT,                           -- NULL for instant
    period_end      TEXT NOT NULL,
    duration_days   INTEGER                         -- NULL for instant
) STRICT;

-- Long-form normalized fact: one account value per row. Original text is kept
-- verbatim; amount_text is the canonical Decimal string (commas/blanks stripped),
-- unit_multiplier scales it to currency units (e.g. 1000 for 천원). NULL amount
-- means the source cell was empty/unparseable - never coerced to zero.
CREATE TABLE account_value (
    id                INTEGER PRIMARY KEY,
    report_period_id  INTEGER NOT NULL REFERENCES report_period (id),
    row_ordinal       INTEGER NOT NULL,             -- row order within the statement
    statement_scope   TEXT NOT NULL CHECK (statement_scope IN ('CFS', 'OFS')),
    source_account_id TEXT,                         -- NULL when '-표준계정코드 미사용-'
    account_name      TEXT NOT NULL,                -- account_nm as reported
    account_detail    TEXT,                         -- account_detail as reported
    source_value_text TEXT,                         -- verbatim cell text
    amount_text       TEXT,                         -- canonical Decimal string
    currency          TEXT,                         -- e.g. KRW
    unit_multiplier   INTEGER                       -- e.g. 1, 1000, 1000000
) STRICT;

-- Append-only market data point. Duplicates on (security_id, trade_date) are
-- allowed and distinguished by observed_at; readers take the latest observed_at.
CREATE TABLE market_observation (
    id                 INTEGER PRIMARY KEY,
    security_id        INTEGER NOT NULL REFERENCES security (id),
    trade_date         TEXT NOT NULL,
    close_text         TEXT,
    market_cap_text    TEXT,
    listed_shares_text TEXT,
    currency           TEXT NOT NULL DEFAULT 'KRW',
    observed_at        TEXT NOT NULL
) STRICT;

-- L2: one atomic indicator publication. New snapshot = new row; old runs are
-- never updated. input_fingerprint hashes the selected L1 fact ids so identical
-- inputs are detectable.
CREATE TABLE compute_run (
    id                   INTEGER PRIMARY KEY,
    available_as_of      TEXT NOT NULL,             -- only filings accepted by this time
    ingested_through     TEXT NOT NULL,             -- ingestion cutoff
    formula_set_version  TEXT NOT NULL,
    account_map_version  TEXT NOT NULL,
    selection_policy_json TEXT NOT NULL,            -- scope_order, restatement policy, ...
    input_fingerprint    TEXT NOT NULL,
    status               TEXT NOT NULL CHECK (status IN ('complete', 'failed')),
    detail_json          TEXT,
    started_at           TEXT NOT NULL,
    finished_at          TEXT
) STRICT;

-- One indicator value for one subject within one compute_run. value_text is a
-- canonical Decimal string; NULL when status != 'ok'. Missing data is a status,
-- never a zero.
CREATE TABLE indicator_value (
    id              INTEGER PRIMARY KEY,
    compute_run_id  INTEGER NOT NULL REFERENCES compute_run (id),
    subject_kind    TEXT NOT NULL CHECK (subject_kind IN ('corporation', 'security')),
    subject_id      INTEGER NOT NULL,
    indicator_code  TEXT NOT NULL,
    basis           TEXT NOT NULL,                  -- v1: always 'annual'
    value_text      TEXT,
    status          TEXT NOT NULL CHECK (status IN ('ok', 'missing', 'not_applicable', 'invalid_input')),
    reason_code     TEXT,
    input_refs_json TEXT,                           -- L1 fact ids the value derives from
    created_at      TEXT NOT NULL
) STRICT;

-- One value per (subject, indicator, basis) per run, enforced per subject kind.
CREATE UNIQUE INDEX ux_indicator_value_corporation
    ON indicator_value (compute_run_id, subject_id, indicator_code, basis)
    WHERE subject_kind = 'corporation';

CREATE UNIQUE INDEX ux_indicator_value_security
    ON indicator_value (compute_run_id, subject_id, indicator_code, basis)
    WHERE subject_kind = 'security';

-- One screening execution against one compute_run. The spec is persisted as
-- canonical JSON + sha256 so results are reproducible and comparable.
CREATE TABLE screen_run (
    id            INTEGER PRIMARY KEY,
    compute_run_id INTEGER NOT NULL REFERENCES compute_run (id),
    spec_name     TEXT NOT NULL,
    spec_json     TEXT NOT NULL,
    spec_sha256   TEXT NOT NULL,
    created_at    TEXT NOT NULL
) STRICT;

-- Per-corporation outcome of a screen_run. passed corporations get a rank and
-- score; details_json records filter/term decisions and missing-data reasons.
CREATE TABLE screen_result (
    id             INTEGER PRIMARY KEY,
    screen_run_id  INTEGER NOT NULL REFERENCES screen_run (id),
    corporation_id INTEGER NOT NULL REFERENCES corporation (id),
    passed         INTEGER NOT NULL CHECK (passed IN (0, 1)),
    rank           INTEGER,
    score_text     TEXT,
    details_json   TEXT
) STRICT;
