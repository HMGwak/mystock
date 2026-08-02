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

-- Periodic DART filings only. These rows describe filing history; they are
-- deliberately not a financial-payload freshness source.
CREATE TABLE IF NOT EXISTS l1b_dart_filing (
    rcept_no       TEXT PRIMARY KEY,
    corp_code      TEXT NOT NULL,
    bsns_year      TEXT NOT NULL,
    reprt_code     TEXT NOT NULL,
    rcept_date     TEXT,
    is_correction  INTEGER NOT NULL CHECK (is_correction IN (0, 1)),
    correction_kind TEXT,
    FOREIGN KEY (corp_code, bsns_year)
        REFERENCES l1b_dart_fiscal_calendar (corp_code, bsns_year) ON DELETE CASCADE
) STRICT;

CREATE INDEX IF NOT EXISTS ix_l1b_dart_filing_combo
    ON l1b_dart_filing (corp_code, bsns_year, reprt_code, rcept_date);

-- Mapping metadata is part of the reproducible L1b build.  The account map
-- bytes are hashed so a changed vocabulary cannot silently feed old L2 runs.
CREATE TABLE IF NOT EXISTS meta_l1b (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
) STRICT;

-- Wide, current-period balance-sheet facts.  NULL means the source did not
-- report or map the account; for example inventories are genuinely absent for
-- many financial companies and are not filled with zero.
CREATE TABLE IF NOT EXISTS l1b_dart_fs_bs (
    corp_code                 TEXT NOT NULL,
    bsns_year                 TEXT NOT NULL,
    reprt_code                TEXT NOT NULL,
    fs_div                    TEXT NOT NULL CHECK (fs_div IN ('CFS', 'OFS')),
    period_end                TEXT NOT NULL,
    period_start              TEXT,
    period_months             INTEGER,
    currency                  TEXT,
    total_assets              INTEGER,
    total_liabilities         INTEGER,
    total_equity              INTEGER,
    current_assets             INTEGER,
    current_liabilities       INTEGER,
    non_current_assets        INTEGER,
    non_current_liabilities   INTEGER,
    inventories               INTEGER,
    trade_receivables         INTEGER,
    source_rcept_no           TEXT NOT NULL,
    mapping_conflicts_json    TEXT,
    PRIMARY KEY (corp_code, bsns_year, reprt_code),
    FOREIGN KEY (corp_code, bsns_year)
        REFERENCES l1b_dart_fiscal_calendar (corp_code, bsns_year) ON DELETE CASCADE
) STRICT;

-- IS and CIS are intentionally unified: DART companies place revenue and
-- profit lines in either statement division.  sj_div records which one won.
CREATE TABLE IF NOT EXISTS l1b_dart_fs_is (
    corp_code                 TEXT NOT NULL,
    bsns_year                 TEXT NOT NULL,
    reprt_code                TEXT NOT NULL,
    fs_div                    TEXT NOT NULL CHECK (fs_div IN ('CFS', 'OFS')),
    sj_div                    TEXT NOT NULL CHECK (sj_div IN ('IS', 'CIS')),
    period_end                TEXT NOT NULL,
    period_start              TEXT NOT NULL,
    period_months             INTEGER NOT NULL,
    currency                  TEXT,
    profit_before_tax         INTEGER,
    net_income                INTEGER,
    net_income_parent         INTEGER,
    income_tax_expense        INTEGER,
    operating_profit          INTEGER,
    comprehensive_income     INTEGER,
    revenue                   INTEGER,
    finance_income            INTEGER,
    finance_costs             INTEGER,
    cost_of_sales             INTEGER,
    gross_profit               INTEGER,
    sga                       INTEGER,
    source_rcept_no           TEXT NOT NULL,
    mapping_conflicts_json    TEXT,
    PRIMARY KEY (corp_code, bsns_year, reprt_code),
    FOREIGN KEY (corp_code, bsns_year)
        REFERENCES l1b_dart_fiscal_calendar (corp_code, bsns_year) ON DELETE CASCADE
) STRICT;

-- Cash-flow values are year-to-date for interim reports (3/6/9 months).
CREATE TABLE IF NOT EXISTS l1b_dart_fs_cf (
    corp_code                 TEXT NOT NULL,
    bsns_year                 TEXT NOT NULL,
    reprt_code                TEXT NOT NULL,
    fs_div                    TEXT NOT NULL CHECK (fs_div IN ('CFS', 'OFS')),
    period_end                TEXT NOT NULL,
    period_start              TEXT NOT NULL,
    period_months             INTEGER NOT NULL,
    currency                  TEXT,
    cfo                       INTEGER,
    cfi                       INTEGER,
    cff                       INTEGER,
    cash_begin                INTEGER,
    cash_end                  INTEGER,
    capex                     INTEGER,
    source_rcept_no           TEXT NOT NULL,
    mapping_conflicts_json    TEXT,
    PRIMARY KEY (corp_code, bsns_year, reprt_code),
    FOREIGN KEY (corp_code, bsns_year)
        REFERENCES l1b_dart_fiscal_calendar (corp_code, bsns_year) ON DELETE CASCADE
) STRICT;

-- Exact L1a payload provenance for every selected financial report division.
CREATE TABLE IF NOT EXISTS l1b_dart_financial_provenance (
    corp_code        TEXT    NOT NULL,
    bsns_year        TEXT    NOT NULL,
    reprt_code       TEXT    NOT NULL,
    fs_div           TEXT    NOT NULL CHECK (fs_div IN ('CFS', 'OFS')),
    fetch_id         INTEGER NOT NULL,
    fetched_at       TEXT    NOT NULL,
    raw_file         TEXT    NOT NULL,
    payload_rcept_no TEXT    NOT NULL,
    payload_sha256   TEXT    NOT NULL,
    http_status      INTEGER,
    api_status       TEXT    NOT NULL,
    api_message      TEXT,
    PRIMARY KEY (corp_code, bsns_year, reprt_code, fs_div),
    FOREIGN KEY (corp_code, bsns_year)
        REFERENCES l1b_dart_fiscal_calendar (corp_code, bsns_year) ON DELETE CASCADE
) STRICT;

-- A latest payload that cannot prove its own receipt is blocked, never
-- replaced by an older attempt.  The key identifies the exact L1a fetch.
CREATE TABLE IF NOT EXISTS l1b_dart_financial_quarantine (
    corp_code        TEXT NOT NULL,
    bsns_year        TEXT NOT NULL,
    reprt_code       TEXT NOT NULL,
    fs_div           TEXT NOT NULL CHECK (fs_div IN ('CFS', 'OFS')),
    fetch_id         INTEGER NOT NULL,
    reason_code      TEXT NOT NULL,
    evidence_json    TEXT NOT NULL CHECK (json_valid(evidence_json)),
    detector_version TEXT NOT NULL,
    PRIMARY KEY (corp_code, bsns_year, reprt_code, fs_div, fetch_id, reason_code)
) STRICT;

-- Common plus all linked preferred issue capitalization. A missing preferred
-- quote deliberately propagates NULL into total_market_cap.
CREATE TABLE IF NOT EXISTS l1b_krx_market_cap_daily (
    stock_code            TEXT    NOT NULL,
    trade_date            TEXT    NOT NULL,
    common_market_cap     INTEGER NOT NULL,
    preferred_market_cap  INTEGER,
    total_market_cap      INTEGER,
    preferred_issue_count INTEGER NOT NULL,
    preferred_issues_json TEXT CHECK (json_valid(preferred_issues_json)),
    PRIMARY KEY (stock_code, trade_date),
    FOREIGN KEY (stock_code) REFERENCES l1b_dart_corp (stock_code)
        ON UPDATE CASCADE ON DELETE CASCADE
) STRICT;

-- A proven fiscal-year calendar, one row per financial company-year cell.
-- It is derived from L1a report names and validated against every filing in
-- the cell; cells that cannot be proven are deliberately absent.  The
-- period columns describe the actual annual fiscal span, so a fiscal-month
-- transition year can have a period_months value other than 12.
CREATE TABLE IF NOT EXISTS l1b_dart_fiscal_calendar (
    corp_code         TEXT    NOT NULL,
    bsns_year         TEXT    NOT NULL,
    fiscal_month      INTEGER NOT NULL CHECK (fiscal_month BETWEEN 1 AND 12),
    period_start      TEXT    NOT NULL,
    period_end        TEXT    NOT NULL,
    period_months     INTEGER NOT NULL,
    source            TEXT    NOT NULL CHECK (source IN ('annual_report','carried_forward')),
    evidence_rcept_no TEXT,
    acc_mt_observed   INTEGER,
    verified_filings  INTEGER NOT NULL,
    PRIMARY KEY (corp_code, bsns_year)
) STRICT;

-- One deterministic, reviewable reason for each company-year identity that
-- remains unresolved or has a material identity anomaly.  evidence_json
-- preserves the observations used by the detector; unblock_criterion keeps
-- an open item machine-actionable instead of turning it into a permanent
-- ignore list.  Calculation eligibility is determined solely by the presence
-- of the matching row in l1b_dart_fiscal_calendar; blocks_calculation is a
-- convenience copy of that fact and the derive step verifies they agree.
CREATE TABLE IF NOT EXISTS l1b_identity_quarantine (
    corp_code             TEXT NOT NULL,
    bsns_year             TEXT NOT NULL,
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
    PRIMARY KEY (corp_code, bsns_year, rcept_no)
) STRICT;
