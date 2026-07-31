-- 0006: retire the FDR-shaped market observation table.
--
-- Price data is KRX-only and lands in l1b_price_daily (added in 0003, sourced
-- in 0004). l1b_market_observation carried FinanceDataReader snapshots; no code
-- reads it and no table references it by foreign key, so it goes.
--
-- Relative-path enforcement for l1a_raw_file.file_path is NOT done here: adding
-- a CHECK needs a table rebuild, and l1a_normalization_run holds a foreign key
-- into l1a_raw_file while apply_schema runs each file inside a transaction
-- (where PRAGMA foreign_keys is a no-op). The guarantee lives in
-- db/storage/paths.py:stored_path_text instead, which now rejects paths outside
-- DATA_ROOT rather than silently storing them absolute.

DROP TABLE IF EXISTS l1b_market_observation;
