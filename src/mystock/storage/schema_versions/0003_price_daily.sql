-- 0003_price_daily.sql
-- Wide daily price table (l1b): one row per (security, trade_date), one column
-- per metric. Unlike the long-form statement store (l1b_account_value), new
-- price metrics are added as NEW COLUMNS by future migrations; rows predating
-- a column simply hold NULL in it (never 0).
--
-- Insert rule: INSERT OR IGNORE - first write wins, rows are never UPDATEd
-- (corrections/restated prices are a future, explicit decision).
--
-- Values are canonical Decimal TEXT (SQLite has no decimal); missing or
-- unparseable source values become NULL, never 0.
--
-- Column provenance:
--   open/high/low/close/volume  : OHLCV fetch (FinanceDataReader), 'fdr'
--   amount (거래대금)           : NULL until a source provides it
--   marcap / listed_shares      : backfilled from l1b_market_observation
--                                 snapshots where (security, date) matches;
--                                 historical dates stay NULL until pykrx
--                                 (or another historical marcap source) lands.

CREATE TABLE l1b_price_daily (
    security_id         INTEGER NOT NULL REFERENCES l1b_security (id),
    trade_date          TEXT NOT NULL,
    open_text           TEXT,
    high_text           TEXT,
    low_text            TEXT,
    close_text          TEXT,
    volume_text         TEXT,               -- 거래량
    amount_text         TEXT,               -- 거래대금 (없으면 NULL)
    marcap_text         TEXT,               -- 시가총액 (당일 스냅샷분만, 과거는 NULL - pykrx 도입 전까지)
    listed_shares_text  TEXT,               -- 상장주식수 (스냅샷분만)
    source              TEXT NOT NULL DEFAULT 'fdr',
    first_ingested_at   TEXT NOT NULL,
    PRIMARY KEY (security_id, trade_date)
) STRICT;

-- Date-first scans (e.g. "everything that traded on D") without security_id.
CREATE INDEX ix_l1b_price_daily_trade_date ON l1b_price_daily (trade_date);
