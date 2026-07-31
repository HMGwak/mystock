-- 0002_layer_prefixes.sql
-- Renames all 16 tables to layer-prefixed names:
--   l1a_*  raw ingestion layer (raw_file, ingestion_run, normalization_run)
--   l1b_*  normalized facts layer (corporation, corporation_profile, security,
--          filing, report_period, account_value, market_observation)
--   l2_*   derived layer (compute_run, indicator_value, screen_run, screen_result)
--   meta_* bookkeeping (api_quota_day, schema_migration)
--
-- SQLite's ALTER TABLE ... RENAME TO rewrites dependent objects (foreign key
-- REFERENCES clauses, triggers, indexes) to the new name, so constraints keep
-- working. Triggers and the partial unique indexes keep their OLD names after a
-- table rename, so they are dropped and recreated here with prefixed names.
--
-- schema_migration is renamed LAST: the migration runner inserts this file's
-- bookkeeping row after the script body, into whichever bookkeeping table
-- exists (schema_migration pre-0002, meta_schema_migration from 0002 on).

ALTER TABLE raw_file RENAME TO l1a_raw_file;
ALTER TABLE ingestion_run RENAME TO l1a_ingestion_run;
ALTER TABLE normalization_run RENAME TO l1a_normalization_run;

ALTER TABLE corporation RENAME TO l1b_corporation;
ALTER TABLE corporation_profile RENAME TO l1b_corporation_profile;
ALTER TABLE security RENAME TO l1b_security;
ALTER TABLE filing RENAME TO l1b_filing;
ALTER TABLE report_period RENAME TO l1b_report_period;
ALTER TABLE account_value RENAME TO l1b_account_value;
ALTER TABLE market_observation RENAME TO l1b_market_observation;

ALTER TABLE compute_run RENAME TO l2_compute_run;
ALTER TABLE indicator_value RENAME TO l2_indicator_value;
ALTER TABLE screen_run RENAME TO l2_screen_run;
ALTER TABLE screen_result RENAME TO l2_screen_result;

ALTER TABLE api_quota_day RENAME TO meta_api_quota_day;

-- Immutability triggers: renamed to match their table (bodies unchanged).
DROP TRIGGER raw_file_no_update;
CREATE TRIGGER l1a_raw_file_no_update
BEFORE UPDATE ON l1a_raw_file
BEGIN
    SELECT RAISE (ABORT, 'l1a_raw_file is immutable: UPDATE forbidden');
END;

DROP TRIGGER raw_file_no_delete;
CREATE TRIGGER l1a_raw_file_no_delete
BEFORE DELETE ON l1a_raw_file
BEGIN
    SELECT RAISE (ABORT, 'l1a_raw_file is immutable: DELETE forbidden');
END;

-- Partial unique indexes: renamed to match their table (definitions unchanged).
DROP INDEX ux_indicator_value_corporation;
CREATE UNIQUE INDEX ux_l2_indicator_value_corporation
    ON l2_indicator_value (compute_run_id, subject_id, indicator_code, basis)
    WHERE subject_kind = 'corporation';

DROP INDEX ux_indicator_value_security;
CREATE UNIQUE INDEX ux_l2_indicator_value_security
    ON l2_indicator_value (compute_run_id, subject_id, indicator_code, basis)
    WHERE subject_kind = 'security';

-- Bookkeeping rename must be the final statement (see header note).
ALTER TABLE schema_migration RENAME TO meta_schema_migration;
