-- 0005: allow hard_limit = 0 (unlimited local budget; vendor 020 is the real cap).
-- SQLite cannot ALTER CHECK constraints, so rebuild the table.

CREATE TABLE meta_api_quota_day_new (
    source          TEXT NOT NULL CHECK (source IN ('dart', 'market')),
    quota_date      TEXT NOT NULL,
    reserved_calls  INTEGER NOT NULL DEFAULT 0 CHECK (reserved_calls >= 0),
    hard_limit      INTEGER NOT NULL CHECK (hard_limit >= 0),
    PRIMARY KEY (source, quota_date)
) STRICT;

INSERT INTO meta_api_quota_day_new
    SELECT source, quota_date, reserved_calls, hard_limit
    FROM meta_api_quota_day;

DROP TABLE meta_api_quota_day;
ALTER TABLE meta_api_quota_day_new RENAME TO meta_api_quota_day;
