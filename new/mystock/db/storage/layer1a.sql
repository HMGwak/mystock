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
    raw_file     TEXT,                          -- path relative to DATA_ROOT
    UNIQUE (source, endpoint, params_json)      -- the whole resume story is this one key
) STRICT;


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
