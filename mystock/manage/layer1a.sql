-- Layer 1a: API responses, restructured into tables. Nothing is lost here.
--
-- Design rules:
--   * values are stored EXACTLY as the API sent them (text, never cast)
--   * column names are the vendor field names, lowercased - so a row in this
--     table maps 1:1 onto a record in the raw .json.gz, by eye
--   * every field the API returns gets a column, including ones nothing reads yet
--   * no triggers, no checksums, no migration bookkeeping: this database is
--     rebuildable from data/l1_raw/ at any time, so it must be safe to delete
--
-- Interpretation (types, units, joins, filtering) happens in Layer 1b.

-- One API call = one row. Replaces the old ingestion_run/raw_file/
-- normalization_run trio.
CREATE TABLE IF NOT EXISTS fetch (
    id           INTEGER PRIMARY KEY,
    source       TEXT    NOT NULL,              -- 'krx' | 'dart'
    endpoint     TEXT    NOT NULL,              -- 'sto/stk_bydd_trd'
    params_json  TEXT    NOT NULL,              -- {"basDd":"20260730"}, keys sorted
    fetched_at   TEXT    NOT NULL,              -- ISO-8601 UTC
    http_status  INTEGER,
    api_status   TEXT,                          -- DART envelope status ('000','013'); NULL for KRX
    api_message  TEXT,                          -- DART envelope message; NULL for KRX
    row_count    INTEGER NOT NULL DEFAULT 0,    -- 0 is normal (non-trading day / no data)
    raw_file     TEXT                           -- path relative to DATA_ROOT
) STRICT;

-- Every source/endpoint gets one fetch row per distinct params - re-fetching
-- the same request is always a no-op resume-skip or a values-refresh upsert.
--
-- DART financials (fnlttSinglAcntAll.json) is the one exception, excluded by
-- the WHERE clause below: the SAME request params can legitimately return
-- DIFFERENT content over time (a correction/정정 issues a new rcept_no), so
-- every attempt is preserved as its own row instead of being collapsed into
-- one. See dart_financial_row: resume/skip for that endpoint is an
-- application-level decision, not a database constraint - today that's
-- "does this combo have any row at all" (backfill_year's has_report), which
-- is known to miss corrections filed after a combo was first backfilled
-- (see HANDOFF.md; deferred to L2b, not fixed at this layer).
CREATE UNIQUE INDEX IF NOT EXISTS ux_fetch_key ON fetch (source, endpoint, params_json)
    WHERE NOT (source = 'dart' AND endpoint = 'fnlttSinglAcntAll.json');


-- KRX daily quotes: all 15 OutBlock_1 fields, verbatim.
-- One row per (trading day, issue) - the long/narrow shape, because issues are
-- added over time and ~25% of the day x issue grid never exists.
CREATE TABLE IF NOT EXISTS krx_daily_quote (
    fetch_id        INTEGER NOT NULL REFERENCES fetch (id),
    bas_dd          TEXT    NOT NULL,  -- BAS_DD         기준일자 YYYYMMDD
    isu_cd          TEXT    NOT NULL,  -- ISU_CD         종목코드 (6자리)
    isu_nm          TEXT,              -- ISU_NM         종목명
    mkt_nm          TEXT,              -- MKT_NM         KOSPI | KOSDAQ
    sect_tp_nm      TEXT,              -- SECT_TP_NM     소속부; '' for KOSPI
    tdd_clsprc      TEXT,              -- TDD_CLSPRC     종가
    cmpprevdd_prc   TEXT,              -- CMPPREVDD_PRC  전일대비 (signed)
    fluc_rt         TEXT,              -- FLUC_RT        등락률
    tdd_opnprc      TEXT,              -- TDD_OPNPRC     시가
    tdd_hgprc       TEXT,              -- TDD_HGPRC      고가
    tdd_lwprc       TEXT,              -- TDD_LWPRC      저가
    acc_trdvol      TEXT,              -- ACC_TRDVOL     거래량
    acc_trdval      TEXT,              -- ACC_TRDVAL     거래대금
    mktcap          TEXT,              -- MKTCAP         시가총액
    list_shrs       TEXT,              -- LIST_SHRS      상장주식수
    PRIMARY KEY (bas_dd, isu_cd)
) STRICT;

CREATE INDEX IF NOT EXISTS ix_krx_daily_quote_isu_cd ON krx_daily_quote (isu_cd);


-- KRX index daily prices (idx/kospi_dd_trd, idx/kosdaq_dd_trd). One row per
-- (trading day, index class, index name) - every row the API sends is kept,
-- not just the 코스피/코스닥 composites. Unlike krx_daily_quote this table is
-- a typed projection: close_price/fluctuation_rate are REAL (thousands
-- separators stripped at load; '' stays NULL, never zero), because that is
-- the only form anything queries. The verbatim 12-field response is preserved
-- in the IDX_<INDEX>_<yyyymmdd>.json.gz raw files, from which this table can
-- be rebuilt at any time.
CREATE TABLE IF NOT EXISTS krx_index_daily (
    fetch_id         INTEGER NOT NULL REFERENCES fetch (id),
    bas_dd           TEXT    NOT NULL,  -- BAS_DD      기준일자 YYYYMMDD
    idx_clss         TEXT    NOT NULL,  -- IDX_CLSS    KOSPI | KOSDAQ
    idx_nm           TEXT    NOT NULL,  -- IDX_NM      지수명 (코스피, 코스닥, ...)
    close_price      REAL,              -- CLSPRC_IDX  종가 지수
    fluctuation_rate REAL,              -- FLUC_RT     등락률
    PRIMARY KEY (bas_dd, idx_clss, idx_nm)
) STRICT;


-- KRX government-bond daily prices/yields (bon/kts_bydd_trd,
-- 국채전문유통시장). One row per (trading day, issue) - every row the API
-- sends is kept, across all maturities and bond types. Like krx_index_daily
-- this table is a typed projection: close_price/close_yield are REAL
-- (thousands separators stripped at load; '' stays NULL, never zero),
-- because that is the only form anything queries. The verbatim 17-field
-- response is preserved in the BOND_KTS_<yyyymmdd>.json.gz raw files, from
-- which this table can be rebuilt at any time.
CREATE TABLE IF NOT EXISTS krx_bond_daily (
    fetch_id      INTEGER NOT NULL REFERENCES fetch (id),
    bas_dd        TEXT    NOT NULL,  -- BAS_DD           기준일자 YYYYMMDD
    isu_cd        TEXT    NOT NULL,  -- ISU_CD           종목코드
    isu_nm        TEXT    NOT NULL,  -- ISU_NM           종목명
    gov_bond_type TEXT,              -- GOVBND_ISU_TP_NM 국채발행종류 (국고채권, ...)
    close_price   REAL,              -- CLSPRC           종가
    close_yield   REAL,              -- CLSPRC_YD        종가 수익률
    PRIMARY KEY (bas_dd, isu_cd)
) STRICT;


-- DART corp roster (corpCode.xml). Latest-per-corp_code, not a dated snapshot:
-- a full pull is 118,578 rows and most of it is unchanged day to day, so
-- accumulating one full copy per pull would be pointless bulk, not
-- losslessness. The loader only writes a row when modify_date actually
-- differs from what is stored. fetch.params_json = {"as_of": "<pull day>"}
-- still logs each pull attempt (audit trail), independent of this table's
-- row count.
CREATE TABLE IF NOT EXISTS dart_corp (
    fetch_id      INTEGER NOT NULL REFERENCES fetch (id),  -- last fetch that touched this row
    corp_code     TEXT PRIMARY KEY,   -- corp_code
    corp_name     TEXT,               -- corp_name
    corp_eng_name TEXT,               -- corp_eng_name
    stock_code    TEXT,               -- stock_code; unlisted sends a literal ' ' - not trimmed
    modify_date   TEXT                -- modify_date  YYYYMMDD
) STRICT;


-- DART company profile (company.json). A new row every fetch: address/CEO/etc
-- can change between pulls of the same corp_code, and the point of storing
-- this at all is to keep that history instead of only-ever-latest.
-- fetch.params_json = {"corp_code": "...", "as_of": "<pull day>"} - repeat
-- calls on the same day resume-skip; a later day always adds a new row.
CREATE TABLE IF NOT EXISTS dart_company (
    fetch_id      INTEGER PRIMARY KEY REFERENCES fetch (id),
    corp_code     TEXT NOT NULL,   -- corp_code
    corp_name     TEXT,            -- corp_name
    corp_name_eng TEXT,            -- corp_name_eng
    stock_name    TEXT,            -- stock_name
    stock_code    TEXT,            -- stock_code
    ceo_nm        TEXT,            -- ceo_nm (comma-joined when multiple)
    corp_cls      TEXT,            -- corp_cls   Y|K|N|E
    jurir_no      TEXT,            -- jurir_no
    bizr_no       TEXT,            -- bizr_no
    adres         TEXT,            -- adres
    hm_url        TEXT,            -- hm_url
    ir_url        TEXT,            -- ir_url
    phn_no        TEXT,            -- phn_no
    fax_no        TEXT,            -- fax_no
    induty_code   TEXT,            -- induty_code  3-5 chars, variable width
    est_dt        TEXT,            -- est_dt       YYYYMMDD
    acc_mt        TEXT             -- acc_mt       MM
) STRICT;

CREATE INDEX IF NOT EXISTS ix_dart_company_corp_code ON dart_company (corp_code);


-- DART filing list (list.json), all 9 response fields verified against real
-- payloads (50,098 rows collected, 2023-01-02 ~ present - see HANDOFF.md).
--
-- rcept_no is DART's own globally-unique receipt number, so it is a safe
-- natural key independent of fetch identity: re-querying an overlapping date
-- window and finding the same filing again is a harmless no-op insert.
CREATE TABLE IF NOT EXISTS dart_filing (
    fetch_id   INTEGER NOT NULL REFERENCES fetch (id),
    rcept_no   TEXT PRIMARY KEY,   -- rcept_no
    corp_code  TEXT,               -- corp_code
    corp_name  TEXT,               -- corp_name
    stock_code TEXT,               -- stock_code
    corp_cls   TEXT,               -- corp_cls
    report_nm  TEXT,               -- report_nm
    flr_nm     TEXT,               -- flr_nm      제출인명
    rcept_dt   TEXT,               -- rcept_dt    YYYYMMDD - the watermark column
    rm         TEXT                -- rm          비고
) STRICT;

CREATE INDEX IF NOT EXISTS ix_dart_filing_corp_code ON dart_filing (corp_code);
CREATE INDEX IF NOT EXISTS ix_dart_filing_rcept_dt ON dart_filing (rcept_dt);


-- DART financial statement line items (fnlttSinglAcntAll.json). The full
-- 21-field vocabulary across all 11 observed key-set variants - every field
-- the API can send, including the ones the old normalizer dropped:
--   frmtrm_q_amount/frmtrm_q_nm - missing entirely; frmtrm_q_amount alone is
--     a real amount column absent from 61% of statement rows in the old path
--   thstrm_nm/frmtrm_nm/bfefrmtrm_nm - the actual period labels; the old path
--     fabricated period_end from bsns_year instead of keeping these
--   sj_nm - the Korean statement name (BS/IS/etc in Korean)
--
-- fs_div (CFS vs OFS) is a REQUEST parameter with no response field, so it is
-- denormalized onto the row here (from fetch.params_json) for it to exist at
-- all as a value you can query directly.
--
-- response_pos is the 0-based index of this record within the response's
-- `list` array - the only identity every row reliably has (account_id can be
-- the sentinel "-표준계정코드 미사용-" or repeat; there is no clean natural key).
--
-- No UNIQUE constraint on (corp_code,bsns_year,reprt_code,fs_div): see the
-- partial index note on `fetch` above. A correction is a brand new fetch row
-- with a new rcept_no, and its rows live here alongside the original's -
-- nothing is overwritten.
CREATE TABLE IF NOT EXISTS dart_financial_row (
    fetch_id           INTEGER NOT NULL REFERENCES fetch (id),
    response_pos       INTEGER NOT NULL,
    fs_div              TEXT NOT NULL,  -- CFS | OFS (request param, not a response field)
    rcept_no            TEXT,           -- rcept_no
    reprt_code          TEXT,           -- reprt_code
    bsns_year           TEXT,           -- bsns_year
    corp_code           TEXT,           -- corp_code
    sj_div               TEXT,          -- sj_div          BS|IS|CIS|CF|SCE
    sj_nm                TEXT,          -- sj_nm           (dropped by the old normalizer, kept here)
    account_pk           INTEGER NOT NULL REFERENCES dart_account (account_pk),
    thstrm_nm            TEXT,          -- thstrm_nm       (dropped by the old normalizer, kept here)
    thstrm_amount        TEXT,          -- thstrm_amount
    thstrm_add_amount    TEXT,          -- thstrm_add_amount
    frmtrm_nm            TEXT,          -- frmtrm_nm       (dropped by the old normalizer, kept here)
    frmtrm_amount        TEXT,          -- frmtrm_amount
    frmtrm_add_amount    TEXT,          -- frmtrm_add_amount
    frmtrm_q_nm          TEXT,          -- frmtrm_q_nm     (missing from the old normalizer, present on 63% of rows)
    frmtrm_q_amount      TEXT,          -- frmtrm_q_amount (missing from the old normalizer, present on 61% of rows)
    bfefrmtrm_nm         TEXT,          -- bfefrmtrm_nm    (dropped by the old normalizer, kept here)
    bfefrmtrm_amount     TEXT,          -- bfefrmtrm_amount
    ord                  TEXT,          -- ord             verbatim text, not int-cast
    currency             TEXT,          -- currency        KRW | USD - not a scale unit
    PRIMARY KEY (fetch_id, response_pos)
) STRICT;

CREATE TABLE IF NOT EXISTS dart_account (
    account_pk           INTEGER PRIMARY KEY,
    account_id           TEXT NOT NULL,  -- verbatim incl. '-' sentinel; '' for NULL
    account_nm           TEXT NOT NULL,  -- verbatim; '' for NULL
    account_detail       TEXT NOT NULL,  -- verbatim incl. '-' sentinel; '' for NULL
    UNIQUE (account_id, account_nm, account_detail)
) STRICT;

CREATE INDEX IF NOT EXISTS ix_dart_financial_row_account
    ON dart_financial_row (account_pk);

CREATE INDEX IF NOT EXISTS ix_dart_financial_row_corp_year
    ON dart_financial_row (corp_code, bsns_year, reprt_code);
CREATE INDEX IF NOT EXISTS ix_dart_financial_row_rcept_no
    ON dart_financial_row (rcept_no);


-- DART dividend allotment matters (alotMatter.json); only the annual report
-- (reprt_code 11011) carries these facts. One row per
-- (corp, year, report, se, stock_knd) - the response's natural grain, e.g.
-- "주당 현금배당금(원)" appears once per stock kind (보통주/우선주). Values are
-- stored verbatim ("1,446", "-"); interpretation happens in L1b.
--
-- Unlike dart_financial_row this table upserts by natural key: alotMatter
-- stays under the ux_fetch_key params-unique index (one fetch ledger row per
-- params), so a corrected payload refreshes values in place rather than
-- appending a parallel copy.
CREATE TABLE IF NOT EXISTS dart_dividend (
    fetch_id   INTEGER NOT NULL REFERENCES fetch (id),
    corp_code  TEXT NOT NULL,   -- corp_code (request param; also on every row)
    bsns_year  TEXT NOT NULL,   -- bsns_year (request param; not a response field)
    reprt_code TEXT NOT NULL,   -- reprt_code (request param; not a response field)
    rcept_no   TEXT,            -- rcept_no
    se         TEXT NOT NULL,   -- se         구분 (e.g. 주당 현금배당금(원))
    stock_knd  TEXT NOT NULL,   -- stock_knd  주식종류 (보통주 | 우선주)
    thstrm     TEXT,            -- thstrm     당기
    frmtrm     TEXT,            -- frmtrm     전기
    lwfr       TEXT,            -- lwfr       전전기
    stlm_dt    TEXT,            -- stlm_dt    결산기준일
    PRIMARY KEY (corp_code, bsns_year, reprt_code, se, stock_knd)
) STRICT;

CREATE INDEX IF NOT EXISTS ix_dart_dividend_corp_year
    ON dart_dividend (corp_code, bsns_year, reprt_code);
