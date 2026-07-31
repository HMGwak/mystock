-- 0007: fix l1b_price_daily.source's stale default (DDL only).
--
-- source's default was still 'fdr', a leftover from before the KRX
-- migration; code has always inserted 'krx' explicitly so the default was
-- dead, but SQLite has no ALTER COLUMN SET DEFAULT, so this rebuilds the
-- table. No FK references l1b_price_daily, so the rebuild is safe here -
-- unlike 0006's l1a_raw_file rebuild, which was blocked by
-- l1a_normalization_run's FK into it.
--
-- Any leftover source='fdr' rows and the l2_indicator_value rows that cited
-- them are purged separately, before this file runs, with exact JSON parsing
-- rather than fragile in-SQL string matching against input_refs_json.

CREATE TABLE l1b_price_daily_new (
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
    source              TEXT NOT NULL DEFAULT 'krx',
    first_ingested_at   TEXT NOT NULL,
    PRIMARY KEY (security_id, trade_date)
) STRICT;

INSERT INTO l1b_price_daily_new SELECT * FROM l1b_price_daily;

DROP TABLE l1b_price_daily;
ALTER TABLE l1b_price_daily_new RENAME TO l1b_price_daily;

CREATE INDEX ix_l1b_price_daily_trade_date ON l1b_price_daily (trade_date);
