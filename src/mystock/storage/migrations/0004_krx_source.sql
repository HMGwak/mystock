-- 0004_krx_source.sql
-- Admit 'krx' (KRX OpenAPI) as an ingestion source alongside 'dart'/'market'.
-- SQLite cannot alter a CHECK constraint, so the three source-checked tables
-- (meta_api_quota_day, l1a_ingestion_run, l1a_raw_file) are rebuilt by
-- copy + drop + rename. l1a_raw_file's immutability triggers are recreated
-- (DROP TABLE removes its triggers; RENAME keeps them).
--
-- DROP TABLE with foreign_keys=ON would run an implicit DELETE that child
-- tables (l1a_raw_file -> l1a_ingestion_run, l1a_normalization_run ->
-- l1a_raw_file) reject, so foreign keys are disabled for the rebuild. The
-- runner wraps migration bodies in BEGIN; PRAGMA foreign_keys is a no-op
-- inside a transaction, so this script ends that transaction first and
-- re-enables enforcement at the end (the runner's pre-migration backup
-- covers the non-atomic window).

COMMIT;
PRAGMA foreign_keys=OFF;
BEGIN;

CREATE TABLE meta_api_quota_day_new (
    source          TEXT NOT NULL CHECK (source IN ('dart', 'market', 'krx')),
    quota_date      TEXT NOT NULL,                  -- KST calendar date YYYY-MM-DD
    reserved_calls  INTEGER NOT NULL DEFAULT 0 CHECK (reserved_calls >= 0),
    hard_limit      INTEGER NOT NULL CHECK (hard_limit > 0),
    PRIMARY KEY (source, quota_date)
) STRICT;
INSERT INTO meta_api_quota_day_new SELECT * FROM meta_api_quota_day;
DROP TABLE meta_api_quota_day;
ALTER TABLE meta_api_quota_day_new RENAME TO meta_api_quota_day;

CREATE TABLE l1a_ingestion_run_new (
    id          INTEGER PRIMARY KEY,
    source      TEXT NOT NULL CHECK (source IN ('dart', 'market', 'krx')),
    kind        TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    outcome     TEXT,                               -- complete | failed | quota_exhausted
    detail_json TEXT
) STRICT;
INSERT INTO l1a_ingestion_run_new SELECT * FROM l1a_ingestion_run;
DROP TABLE l1a_ingestion_run;
ALTER TABLE l1a_ingestion_run_new RENAME TO l1a_ingestion_run;

CREATE TABLE l1a_raw_file_new (
    id                  INTEGER PRIMARY KEY,
    ingestion_run_id    INTEGER NOT NULL REFERENCES l1a_ingestion_run (id),
    source              TEXT NOT NULL CHECK (source IN ('dart', 'market', 'krx')),
    endpoint            TEXT NOT NULL,
    request_fingerprint TEXT NOT NULL,
    revision_token      TEXT,
    request_json        TEXT NOT NULL,
    requested_at        TEXT NOT NULL,
    received_at         TEXT NOT NULL,
    http_status         INTEGER NOT NULL,
    vendor_status       TEXT,
    vendor_message      TEXT,
    storage_codec       TEXT NOT NULL CHECK (storage_codec IN ('identity', 'gzip')),
    file_path           TEXT NOT NULL,
    payload_sha256      TEXT NOT NULL
) STRICT;
INSERT INTO l1a_raw_file_new SELECT * FROM l1a_raw_file;
DROP TABLE l1a_raw_file;
ALTER TABLE l1a_raw_file_new RENAME TO l1a_raw_file;

CREATE TRIGGER l1a_raw_file_no_update
BEFORE UPDATE ON l1a_raw_file
BEGIN
    SELECT RAISE (ABORT, 'l1a_raw_file is immutable: UPDATE forbidden');
END;

CREATE TRIGGER l1a_raw_file_no_delete
BEFORE DELETE ON l1a_raw_file
BEGIN
    SELECT RAISE (ABORT, 'l1a_raw_file is immutable: DELETE forbidden');
END;

COMMIT;
PRAGMA foreign_keys=ON;
