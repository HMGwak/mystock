-- Layer 1b: report-grain facts derived from Layer 1a.
--
-- Design rules:
--   * table names carry no layer prefix - the database file is the
--     namespace, and a name that repeats the file name is noise
--   * numeric fields are CAST to INTEGER - Layer 1a keeps everything TEXT;
--     this is where "220000" becomes an actual number
--   * a field that is a pure function of other kept fields is dropped, not
--     copied - see the per-table notes below for what was verified
--   * no migrations, no triggers: this database is rebuildable from
--     layer1a.db at any time (see mystock/db/derive/), so it must be safe
--     to delete
--   * report identity lives in fiscal_period; every statement table is
--     keyed by the report triple (corp_code, period_end, reprt_code), and
--     dart_bsns_year is carried as metadata only - never as a key
--
-- See PLAN-L1B.md for the measurements behind the column-level decisions.

-- Listed, common-stock DART issuers - the identifiers L2's screening needs.
-- "Listed" here means matched against the most recent KRX trading day
-- (dart_corp itself has no listing-date field, so "currently on the
-- exchange" is the only test available); dart_corp's 118,578 rows (mostly
-- unlisted subsidiaries, funds, etc.) reduce to ~2,650 this way.
--
-- fiscal_month comes from dart_company.acc_mt and is display metadata only.
-- Fiscal identity is proven from report-name suffixes in fiscal_period and
-- must never be derived from this column.
--
-- induty_code (업종코드, 2-5 digits; kept as TEXT so a leading zero survives)
-- is here for industry-based screening (e.g. excluding financials).
--
-- dart_company accumulates a new row every fetch (its history is the point
-- - see layer1a.sql), so fiscal_month and induty_code are both read from
-- the SAME latest row per corp_code (MAX(fetch_id)); pulling them from two
-- different fetches would let them describe two different points in time.
CREATE TABLE IF NOT EXISTS corp (
    corp_code      TEXT    PRIMARY KEY,
    stock_code     TEXT    NOT NULL UNIQUE,  -- trimmed; the price_daily join key
    corp_name      TEXT    NOT NULL,
    corp_cls       TEXT    NOT NULL,  -- Y|K|N|E (dart_company.corp_cls)
    fiscal_month   INTEGER NOT NULL,  -- 1-12, display metadata only
    induty_code    TEXT    NOT NULL
) STRICT;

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
-- row is kept only when its isu_cd matches a trimmed corp.stock_code.  The
-- handful of KRX issues that never match are, in full, preferred shares
-- (…우/우B and two 전환 issues) - confirmed by inspection, not assumed.
CREATE TABLE IF NOT EXISTS price_daily (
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

CREATE INDEX IF NOT EXISTS ix_price_daily_trade_date
    ON price_daily (trade_date);

-- Common plus all linked preferred issue capitalization. A missing preferred
-- quote deliberately propagates NULL into total_market_cap.
CREATE TABLE IF NOT EXISTS market_cap_daily (
    stock_code            TEXT    NOT NULL,
    trade_date            TEXT    NOT NULL,
    common_market_cap     INTEGER NOT NULL,
    preferred_market_cap  INTEGER,
    total_market_cap      INTEGER,
    preferred_issue_count INTEGER NOT NULL,
    preferred_issues_json TEXT CHECK (json_valid(preferred_issues_json)),
    PRIMARY KEY (stock_code, trade_date),
    FOREIGN KEY (stock_code) REFERENCES corp (stock_code)
        ON UPDATE CASCADE ON DELETE CASCADE
) STRICT;

-- Mapping metadata is part of the reproducible L1b build.  The account map
-- bytes are hashed so a changed vocabulary cannot silently feed old L2 runs.
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
) STRICT;

-- Report identity, one row per financial report.  The key is the report
-- itself, never the DART business year: dart_bsns_year is the filing label
-- and is metadata only.  Identity is proven from report-name suffix dates
-- alone - never from corp.fiscal_month or acc_mt.  Reports whose identity
-- cannot be proven stay here as unresolved rows so same-period indicators
-- keep a complete universe; the CHECK below is what keeps an unresolved row
-- from carrying half-derived period facts.
CREATE TABLE IF NOT EXISTS fiscal_period (
    corp_code            TEXT NOT NULL,
    period_end           TEXT NOT NULL,
    reprt_code           TEXT NOT NULL
        CHECK (reprt_code IN ('11013','11012','11014','11011')),
    dart_bsns_year       TEXT NOT NULL,
    period_start         TEXT,
    period_months        INTEGER,
    fiscal_year          INTEGER,
    fiscal_quarter       INTEGER CHECK (fiscal_quarter BETWEEN 1 AND 4),
    fiscal_year_end      TEXT,
    is_transition_period INTEGER NOT NULL DEFAULT 0
        CHECK (is_transition_period IN (0,1)),
    identity_status      TEXT NOT NULL
        CHECK (identity_status IN ('resolved','unresolved')),
    source               TEXT
        CHECK (source IN ('annual_report','carried_forward')),
    evidence_json        TEXT NOT NULL CHECK (json_valid(evidence_json)),
    PRIMARY KEY (corp_code, period_end, reprt_code),
    CHECK (
        (
            identity_status='resolved'
            AND source IS NOT NULL
            AND period_start IS NOT NULL
            AND period_months IS NOT NULL
            AND fiscal_year IS NOT NULL
            AND fiscal_quarter IS NOT NULL
            AND fiscal_year_end IS NOT NULL
        )
        OR (
            identity_status='unresolved'
            AND source IS NULL
            AND period_start IS NULL
            AND period_months IS NULL
            AND fiscal_year IS NULL
            AND fiscal_quarter IS NULL
            AND fiscal_year_end IS NULL
            AND is_transition_period=0
        )
    )
) STRICT;

-- Periodic DART filings only. These rows describe filing history; they are
-- deliberately not a financial-payload freshness source, and deliberately
-- carry no foreign key to fiscal_period: a filing exists whether or not its
-- report identity could be proven.
CREATE TABLE IF NOT EXISTS filing (
    rcept_no        TEXT PRIMARY KEY,
    corp_code       TEXT NOT NULL,
    dart_bsns_year  TEXT NOT NULL,
    reprt_code      TEXT NOT NULL,
    rcept_date      TEXT,
    is_correction   INTEGER NOT NULL CHECK (is_correction IN (0, 1)),
    correction_kind TEXT
) STRICT;

CREATE INDEX IF NOT EXISTS ix_filing_combo
    ON filing (corp_code, dart_bsns_year, reprt_code, rcept_date);

-- Wide, current-period balance-sheet facts.  A balance sheet is an instant,
-- so it carries period_end only - no period_start/period_months.  NULL means
-- the source did not report or map the account; for example inventories are
-- genuinely absent for many financial companies and are not filled with zero.
CREATE TABLE IF NOT EXISTS fs_bs (
    corp_code                 TEXT NOT NULL,
    period_end                TEXT NOT NULL,
    reprt_code                TEXT NOT NULL,
    dart_bsns_year            TEXT NOT NULL,
    fs_div                    TEXT NOT NULL CHECK (fs_div IN ('CFS', 'OFS')),
    currency                  TEXT,
    total_assets              INTEGER,
    total_liabilities         INTEGER,
    total_equity              INTEGER,
    current_assets            INTEGER,
    current_liabilities       INTEGER,
    non_current_assets        INTEGER,
    non_current_liabilities   INTEGER,
    inventories               INTEGER,
    trade_receivables         INTEGER,
    cash_and_equivalents      INTEGER,
    short_term_financial_assets INTEGER,
    short_term_borrowings     INTEGER,
    current_long_term_borrowings INTEGER,
    current_bonds             INTEGER,
    long_term_borrowings      INTEGER,
    bonds_payable             INTEGER,
    source_rcept_no           TEXT NOT NULL,
    mapping_conflicts_json    TEXT,
    PRIMARY KEY (corp_code, period_end, reprt_code),
    FOREIGN KEY (corp_code, period_end, reprt_code)
        REFERENCES fiscal_period (corp_code, period_end, reprt_code) ON DELETE CASCADE
) STRICT;

-- IS and CIS are intentionally unified: DART companies place revenue and
-- profit lines in either statement division.  sj_div records which one won.
-- An income statement spans a duration, so period_start/period_months stay
-- NOT NULL and keep the span the filing actually reported.
CREATE TABLE IF NOT EXISTS fs_is (
    corp_code                 TEXT    NOT NULL,
    period_end                TEXT    NOT NULL,
    reprt_code                TEXT    NOT NULL,
    dart_bsns_year            TEXT    NOT NULL,
    fs_div                    TEXT    NOT NULL CHECK (fs_div IN ('CFS', 'OFS')),
    sj_div                    TEXT    NOT NULL CHECK (sj_div IN ('IS', 'CIS')),
    period_start              TEXT    NOT NULL,
    period_months             INTEGER NOT NULL,
    currency                  TEXT,
    profit_before_tax         INTEGER,
    net_income                INTEGER,
    net_income_parent         INTEGER,
    income_tax_expense        INTEGER,
    operating_profit          INTEGER,
    comprehensive_income      INTEGER,
    revenue                   INTEGER,
    finance_income            INTEGER,
    finance_costs             INTEGER,
    interest_expense          INTEGER,
    cost_of_sales             INTEGER,
    gross_profit              INTEGER,
    sga                       INTEGER,
    source_rcept_no           TEXT    NOT NULL,
    mapping_conflicts_json    TEXT,
    PRIMARY KEY (corp_code, period_end, reprt_code),
    FOREIGN KEY (corp_code, period_end, reprt_code)
        REFERENCES fiscal_period (corp_code, period_end, reprt_code) ON DELETE CASCADE
) STRICT;

-- Cash-flow values are year-to-date for interim reports (3/6/9 months).
CREATE TABLE IF NOT EXISTS fs_cf (
    corp_code                 TEXT    NOT NULL,
    period_end                TEXT    NOT NULL,
    reprt_code                TEXT    NOT NULL,
    dart_bsns_year            TEXT    NOT NULL,
    fs_div                    TEXT    NOT NULL CHECK (fs_div IN ('CFS', 'OFS')),
    period_start              TEXT    NOT NULL,
    period_months             INTEGER NOT NULL,
    currency                  TEXT,
    cfo                       INTEGER,
    cfi                       INTEGER,
    cff                       INTEGER,
    cash_begin                INTEGER,
    cash_end                  INTEGER,
    capex                     INTEGER,
    source_rcept_no           TEXT    NOT NULL,
    mapping_conflicts_json    TEXT,
    PRIMARY KEY (corp_code, period_end, reprt_code),
    FOREIGN KEY (corp_code, period_end, reprt_code)
        REFERENCES fiscal_period (corp_code, period_end, reprt_code) ON DELETE CASCADE
) STRICT;

-- Exact L1a payload provenance for every selected financial report division.
CREATE TABLE IF NOT EXISTS financial_provenance (
    corp_code        TEXT    NOT NULL,
    period_end       TEXT    NOT NULL,
    reprt_code       TEXT    NOT NULL,
    fs_div           TEXT    NOT NULL CHECK (fs_div IN ('CFS', 'OFS')),
    dart_bsns_year   TEXT    NOT NULL,
    fetch_id         INTEGER NOT NULL,
    fetched_at       TEXT    NOT NULL,
    raw_file         TEXT    NOT NULL,
    payload_rcept_no TEXT    NOT NULL,
    payload_sha256   TEXT    NOT NULL,
    http_status      INTEGER,
    api_status       TEXT    NOT NULL,
    api_message      TEXT,
    PRIMARY KEY (corp_code, period_end, reprt_code, fs_div),
    FOREIGN KEY (corp_code, period_end, reprt_code)
        REFERENCES fiscal_period (corp_code, period_end, reprt_code) ON DELETE CASCADE
) STRICT;

-- A latest payload that cannot prove its own receipt is blocked, never
-- replaced by an older attempt.  The key identifies the exact L1a fetch, so
-- this table keeps history grain and takes no foreign key: a quarantined
-- payload frequently has no provable report identity at all.  period_end is
-- nullable for exactly that reason.
CREATE TABLE IF NOT EXISTS financial_quarantine (
    corp_code        TEXT NOT NULL,
    dart_bsns_year   TEXT NOT NULL,
    reprt_code       TEXT NOT NULL,
    fs_div           TEXT NOT NULL CHECK (fs_div IN ('CFS', 'OFS')),
    fetch_id         INTEGER NOT NULL,
    reason_code      TEXT NOT NULL,
    period_end       TEXT,
    evidence_json    TEXT NOT NULL CHECK (json_valid(evidence_json)),
    detector_version TEXT NOT NULL,
    PRIMARY KEY (corp_code, dart_bsns_year, reprt_code, fs_div, fetch_id, reason_code)
) STRICT;

-- One deterministic, reviewable reason for each identity that remains
-- unresolved or carries a material anomaly.  evidence_json preserves the
-- observations used by the detector; unblock_criterion keeps an open item
-- machine-actionable instead of turning it into a permanent ignore list.
-- This is diagnostic history at filing grain, so it keeps its own key and
-- takes no foreign key: calculation eligibility is decided solely by
-- fiscal_period.identity_status.
CREATE TABLE IF NOT EXISTS identity_quarantine (
    corp_code             TEXT NOT NULL,
    dart_bsns_year        TEXT NOT NULL,
    rcept_no              TEXT NOT NULL,
    report_nm             TEXT,
    reprt_code_financial  TEXT,
    report_suffix_year    TEXT,
    report_suffix_month   TEXT,
    acc_mt_observed       INTEGER,
    inferred_fiscal_month INTEGER,
    reason_code            TEXT NOT NULL,
    blocks_calculation     INTEGER NOT NULL CHECK (blocks_calculation IN (0, 1)),
    evidence_json          TEXT CHECK (json_valid(evidence_json)),
    detector_version       TEXT NOT NULL,
    resolution_status      TEXT NOT NULL,
    resolution_note        TEXT,
    unblock_criterion      TEXT,
    unblock_condition_json TEXT CHECK (json_valid(unblock_condition_json)),
    PRIMARY KEY (corp_code, dart_bsns_year, rcept_no)
) STRICT;

CREATE TABLE IF NOT EXISTS index_daily (
    index_name   TEXT NOT NULL CHECK (index_name IN ('KOSPI','KOSDAQ')),
    trade_date   TEXT NOT NULL,
    close_price  REAL NOT NULL,
    PRIMARY KEY (index_name, trade_date)
) STRICT;

CREATE TABLE IF NOT EXISTS dividend (
    corp_code        TEXT NOT NULL,
    period_end       TEXT NOT NULL,
    stock_kind       TEXT NOT NULL CHECK (stock_kind IN ('보통주','우선주')),
    dps              REAL,
    dividend_yield   REAL,
    PRIMARY KEY (corp_code, period_end, stock_kind)
) STRICT;

CREATE TABLE IF NOT EXISTS stock_beta (
    stock_code   TEXT NOT NULL,
    period_end   TEXT NOT NULL,
    benchmark    TEXT NOT NULL,
    beta_raw     REAL,
    beta_blume   REAL,
    observations INTEGER NOT NULL,
    method       TEXT NOT NULL,
    PRIMARY KEY (stock_code, period_end)
) STRICT;

CREATE TABLE IF NOT EXISTS rate_daily (
    rate_type  TEXT NOT NULL CHECK (rate_type IN ('KTB10Y','KTB3Y')),
    trade_date TEXT NOT NULL,
    yield      REAL NOT NULL,
    isu_cd     TEXT NOT NULL,
    PRIMARY KEY (rate_type, trade_date)
) STRICT;
