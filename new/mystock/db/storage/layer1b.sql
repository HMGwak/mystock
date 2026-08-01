-- Layer 1b: derived from Layer 1a, types and identifiers pinned down.
--
-- Design rules:
--   * numeric fields are CAST to INTEGER - Layer 1a keeps everything TEXT;
--     this is where "220000" becomes an actual number
--   * a field that's a pure function of other kept fields is dropped, not
--     copied - see the per-table notes below for what was verified
--   * no migrations, no triggers: this database is rebuildable from
--     layer1a.db at any time (see mystock/db/derive/), so it must be safe
--     to delete
--
-- See PLAN-L1B.md for the reasoning and the measurements behind each
-- decision below (this is stage 1 of that plan: price + corp roster only).

-- KRX daily quotes, common-stock issues only.
--
-- Dropped columns (all derivable from what's kept here - see PLAN-L1B.md
-- for the measurements):
--   mktcap          close_price * listed_shares - verified an exact match
--                   on every issue on a sample day (2,763/2,763)
--   cmpprevdd_prc   yesterday's close_price for the same stock_code, minus
--                   today's - computable from the row before this one
--   fluc_rt         the same difference, as a percentage
--
-- Preferred stock is excluded by construction, not by a name heuristic: a
-- row is kept only when its isu_cd matches a trimmed dart_corp.stock_code.
-- The handful of KRX issues that never match are, in full, preferred shares
-- (…우/우B and two 전환 issues) - confirmed by inspection, not assumed.
CREATE TABLE IF NOT EXISTS l1b_krx_price_daily (
    stock_code     TEXT    NOT NULL,  -- KRX isu_cd == DART stock_code, trimmed
    trade_date     TEXT    NOT NULL,  -- YYYY-MM-DD, from bas_dd (YYYYMMDD)
    isu_nm         TEXT    NOT NULL,
    mkt_nm         TEXT    NOT NULL,  -- KOSPI | KOSDAQ
    sect_tp_nm     TEXT    NOT NULL,  -- '' for plain KOSPI; 관리종목/투자주의환기/etc - screening filter
    close_price    INTEGER NOT NULL,
    open_price     INTEGER NOT NULL,
    high_price     INTEGER NOT NULL,
    low_price      INTEGER NOT NULL,
    volume         INTEGER NOT NULL,
    trading_value  INTEGER NOT NULL,
    listed_shares  INTEGER NOT NULL,
    PRIMARY KEY (stock_code, trade_date)
) STRICT;

CREATE INDEX IF NOT EXISTS ix_l1b_krx_price_daily_trade_date
    ON l1b_krx_price_daily (trade_date);


-- Listed, common-stock DART issuers - the identifiers L2's period math and
-- screening need. "Listed" here means matched against the most recent KRX
-- trading day (dart_corp itself has no listing-date field, so "currently on
-- the exchange" is the only test available); dart_corp's 118,578 rows
-- (mostly unlisted subsidiaries, funds, etc.) reduce to ~2,650 this way.
--
-- fiscal_month comes from dart_company.acc_mt: not every company closes its
-- books in December, and L2's period math silently breaks for the ones that
-- don't (see PLAN-L1B.md's "함정" section) - hence NOT NULL.
--
-- induty_code (업종코드, 2-5 digits; kept as TEXT so a leading zero survives)
-- is here for industry-based screening (e.g. excluding financials).
--
-- dart_company accumulates a new row every fetch (its history is the point
-- - see layer1a.sql), so fiscal_month and induty_code are both read from
-- the SAME latest row per corp_code (MAX(fetch_id)); pulling them from two
-- different fetches would let them describe two different points in time.
CREATE TABLE IF NOT EXISTS l1b_dart_corp (
    corp_code      TEXT    PRIMARY KEY,
    stock_code     TEXT    NOT NULL UNIQUE,  -- trimmed; the l1b_krx_price_daily join key
    corp_name      TEXT    NOT NULL,
    corp_cls       TEXT    NOT NULL,  -- Y|K|N|E (dart_company.corp_cls)
    fiscal_month   INTEGER NOT NULL,  -- 1-12, from dart_company.acc_mt
    induty_code    TEXT    NOT NULL
) STRICT;
