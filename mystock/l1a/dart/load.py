"""Load DART responses into layer1a.db.

Three different resume/write patterns reflect each endpoint's real semantics:

  dart_corp     latest-per-corp_code, only rewritten when modify_date changes
  dart_company  a new row every fetch (history is the point)
  dart_filing   rcept_no is a natural key; re-observing the same filing in an
                overlapping date window is a harmless no-op
  dart_financial_row  a new fetch row for a new raw_file; reloading an
                       already-loaded raw_file resume-skips (never an
                       upsert-by-params - see load_financials)
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, date, datetime

from mystock.l1a.dart.client import (
    COMPANY_FIELDS,
    CORP_FIELDS,
    FILING_FIELDS,
    FINANCIAL_FIELDS,
    Row,
)

CORP_COLUMNS = CORP_FIELDS
COMPANY_COLUMNS = COMPANY_FIELDS
FILING_COLUMNS = FILING_FIELDS
FINANCIAL_COLUMNS = FINANCIAL_FIELDS
_ACCOUNT_COLUMNS = ("account_id", "account_nm", "account_detail")
# Identity (corp_code, bsns_year, reprt_code) comes from the request params -
# alotMatter rows carry no reprt_code/bsns_year fields of their own.
DIVIDEND_COLUMNS: tuple[str, ...] = (
    "rcept_no",
    "se",
    "stock_knd",
    "thstrm",
    "frmtrm",
    "lwfr",
    "stlm_dt",
)


def params_json(params: dict[str, str]) -> str:
    """Canonical parameter text - sorted keys, so the resume key is stable."""
    return json.dumps(params, sort_keys=True, separators=(",", ":"))


def _record_fetch(
    conn: sqlite3.Connection,
    *,
    endpoint: str,
    params: dict[str, str],
    row_count: int,
    fetched_at: str | None,
    http_status: int | None,
    api_status: str | None,
    api_message: str | None,
    raw_file: str | None,
    upsert: bool,
) -> int:
    stamp = fetched_at or datetime.now(UTC).isoformat(timespec="milliseconds")
    if upsert:
        sql = """
        INSERT INTO fetch (source, endpoint, params_json, fetched_at, http_status,
                            api_status, api_message, row_count, raw_file)
        VALUES ('dart', ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (source, endpoint, params_json)
            WHERE NOT (source = 'dart' AND endpoint = 'fnlttSinglAcntAll.json')
            DO UPDATE SET
                fetched_at  = excluded.fetched_at,
                http_status = excluded.http_status,
                api_status  = excluded.api_status,
                api_message = excluded.api_message,
                row_count   = excluded.row_count,
                raw_file    = excluded.raw_file
        RETURNING id
        """
    else:
        # Financials: never upsert. Same params can legitimately recur (a
        # correction) and each attempt is its own row - see layer1a.sql.
        sql = """
        INSERT INTO fetch (source, endpoint, params_json, fetched_at, http_status,
                            api_status, api_message, row_count, raw_file)
        VALUES ('dart', ?, ?, ?, ?, ?, ?, ?, ?)
        RETURNING id
        """
    row = conn.execute(
        sql,
        (
            endpoint,
            params_json(params),
            stamp,
            http_status,
            api_status,
            api_message,
            row_count,
            raw_file,
        ),
    ).fetchone()
    return int(row[0])


# --- dart_corp (corpCode.xml): latest-per-corp_code -------------------------


def load_corp_list(
    conn: sqlite3.Connection,
    entries: list[Row],
    *,
    as_of: date,
    fetched_at: str | None = None,
    http_status: int | None = None,
    raw_file: str | None = None,
) -> tuple[int, int]:
    """Upsert the roster. Only writes a row whose modify_date actually changed.

    Returns (fetch_id, rows_changed). ``rows_changed`` can be far smaller than
    ``len(entries)`` - that is the point (see layer1a.sql's dart_corp note).
    """
    with conn:
        fetch_id = _record_fetch(
            conn,
            endpoint="corpCode.xml",
            params={"as_of": f"{as_of:%Y%m%d}"},
            row_count=len(entries),
            fetched_at=fetched_at,
            http_status=http_status,
            api_status=None,
            api_message=None,
            raw_file=raw_file,
            upsert=True,
        )
        existing = dict(conn.execute("SELECT corp_code, modify_date FROM dart_corp"))
        changed = [
            (
                fetch_id,
                e["corp_code"],
                e["corp_name"],
                e["corp_eng_name"],
                e["stock_code"],
                e["modify_date"],
            )
            for e in entries
            if existing.get(e["corp_code"]) != e["modify_date"]
        ]
        if changed:
            conn.executemany(
                """
                INSERT INTO dart_corp (fetch_id, corp_code, corp_name, corp_eng_name,
                                        stock_code, modify_date)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (corp_code) DO UPDATE SET
                    fetch_id      = excluded.fetch_id,
                    corp_name     = excluded.corp_name,
                    corp_eng_name = excluded.corp_eng_name,
                    stock_code    = excluded.stock_code,
                    modify_date   = excluded.modify_date
                """,
                changed,
            )
    return fetch_id, len(changed)


# --- dart_company (company.json): new row every fetch -----------------------


def load_company(
    conn: sqlite3.Connection,
    corp_code: str,
    row: Row,
    *,
    as_of: date,
    api_status: str | None,
    api_message: str | None,
    fetched_at: str | None = None,
    http_status: int | None = None,
    raw_file: str | None = None,
) -> int:
    """Insert one profile snapshot. Same (corp_code, as_of) resume-skips for free."""
    with conn:
        fetch_id = _record_fetch(
            conn,
            endpoint="company.json",
            params={"corp_code": corp_code, "as_of": f"{as_of:%Y%m%d}"},
            row_count=1 if row else 0,
            fetched_at=fetched_at,
            http_status=http_status,
            api_status=api_status,
            api_message=api_message,
            raw_file=raw_file,
            upsert=True,
        )
        if row:
            columns = ", ".join(COMPANY_COLUMNS)
            placeholders = ", ".join("?" * len(COMPANY_COLUMNS))
            update = ", ".join(f"{c} = excluded.{c}" for c in COMPANY_COLUMNS)
            conn.execute(
                f"""
                INSERT INTO dart_company (fetch_id, {columns})
                VALUES (?, {placeholders})
                ON CONFLICT (fetch_id) DO UPDATE SET {update}
                """,
                (fetch_id, *(row.get(c) for c in COMPANY_COLUMNS)),
            )
    return fetch_id


# --- dart_filing (list.json): rcept_no-keyed, safe to re-observe -----------


def load_filing_page(
    conn: sqlite3.Connection,
    rows: list[Row],
    *,
    bgn_de: str,
    end_de: str,
    page_no: int,
    page_count: int,
    corp_code: str | None,
    last_reprt_at: str | None,
    pblntf_ty: str | None = None,
    api_status: str | None,
    api_message: str | None,
    fetched_at: str | None = None,
    http_status: int | None = None,
    raw_file: str | None = None,
) -> tuple[int, int]:
    """Insert one list.json page. Filings are keyed by rcept_no (natural,
    globally unique, immutable once issued), so an overlapping re-query is a
    harmless no-op - unlike financials, this endpoint's fetch dedup by params
    (page_no included) is safe as designed on `fetch`.

    Returns (fetch_id, rows_inserted). ``rows_inserted`` can be less than
    ``len(rows)`` when filings already seen recur in an overlapping window.
    """
    params: dict[str, str] = {
        "bgn_de": bgn_de,
        "end_de": end_de,
        "page_no": str(page_no),
        "page_count": str(page_count),
    }
    if corp_code is not None:
        params["corp_code"] = corp_code
    if last_reprt_at is not None:
        params["last_reprt_at"] = last_reprt_at
    if pblntf_ty is not None:
        params["pblntf_ty"] = pblntf_ty
    with conn:
        fetch_id = _record_fetch(
            conn,
            endpoint="list.json",
            params=params,
            row_count=len(rows),
            fetched_at=fetched_at,
            http_status=http_status,
            api_status=api_status,
            api_message=api_message,
            raw_file=raw_file,
            upsert=True,
        )
        inserted = 0
        if rows:
            columns = ", ".join(FILING_COLUMNS)
            placeholders = ", ".join("?" * len(FILING_COLUMNS))
            for row in rows:
                cursor = conn.execute(
                    f"""
                    INSERT INTO dart_filing (fetch_id, {columns})
                    VALUES (?, {placeholders})
                    ON CONFLICT (rcept_no) DO NOTHING
                    """,
                    (fetch_id, *(row.get(c) for c in FILING_COLUMNS)),
                )
                inserted += cursor.rowcount
    return fetch_id, inserted


# --- dart_dividend (alotMatter.json): one ledger row per call, upsert rows ----


def load_dividends(
    conn: sqlite3.Connection,
    *,
    corp_code: str,
    bsns_year: str,
    reprt_code: str,
    rows: list[Row],
    api_status: str | None,
    api_message: str | None,
    fetched_at: str | None = None,
    http_status: int | None = None,
    raw_file: str | None = None,
    resume_existing_raw: bool = True,
) -> tuple[int, int]:
    """Insert one alotMatter fetch attempt and upsert its response rows.

    Like load_financials, a 013 no-data call is still recorded in the fetch
    ledger (row_count 0) - that ledger row is what settles the combo for
    reruns. Unlike financials there is no correction-append semantics here:
    alotMatter stays under the fetch params-unique index, so a re-observed
    payload refreshes its dart_dividend rows by natural key instead.

    Returns (fetch_id, rows_written). ``rows_written`` is 0 on a resume-skip.
    """
    with conn:
        if resume_existing_raw and raw_file is not None:
            existing = conn.execute(
                "SELECT id FROM fetch WHERE source='dart'"
                " AND endpoint='alotMatter.json' AND raw_file = ?",
                (raw_file,),
            ).fetchone()
            if existing is not None:
                return int(existing[0]), 0
        fetch_id = _record_fetch(
            conn,
            endpoint="alotMatter.json",
            params={
                "corp_code": corp_code,
                "bsns_year": bsns_year,
                "reprt_code": reprt_code,
            },
            row_count=len(rows),
            fetched_at=fetched_at,
            http_status=http_status,
            api_status=api_status,
            api_message=api_message,
            raw_file=raw_file,
            upsert=True,
        )
        for row in rows:
            conn.execute(
                """
                INSERT INTO dart_dividend (fetch_id, corp_code, bsns_year, reprt_code,
                                           rcept_no, se, stock_knd, thstrm, frmtrm,
                                           lwfr, stlm_dt)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (corp_code, bsns_year, reprt_code, se, stock_knd)
                DO UPDATE SET
                    fetch_id = excluded.fetch_id,
                    rcept_no = excluded.rcept_no,
                    thstrm   = excluded.thstrm,
                    frmtrm   = excluded.frmtrm,
                    lwfr     = excluded.lwfr,
                    stlm_dt  = excluded.stlm_dt
                """,
                (
                    fetch_id,
                    corp_code,
                    bsns_year,
                    reprt_code,
                    row.get("rcept_no"),
                    row.get("se") or "",  # NOT NULL key columns: '' when absent
                    row.get("stock_knd") or "",
                    row.get("thstrm"),
                    row.get("frmtrm"),
                    row.get("lwfr"),
                    row.get("stlm_dt"),
                ),
            )
    return fetch_id, len(rows)


type AccountKey = tuple[str, str, str]
type AccountCache = dict[AccountKey, int]


def account_pk_for(
    conn: sqlite3.Connection,
    cache: AccountCache,
    account_id: str | None,
    account_nm: str | None,
    account_detail: str | None,
) -> int:
    """Resolve (or register) one account dictionary entry and return its pk."""
    key: AccountKey = (account_id or "", account_nm or "", account_detail or "")
    pk = cache.get(key)
    if pk is None:
        conn.execute(
            "INSERT OR IGNORE INTO dart_account (account_id, account_nm, account_detail)"
            " VALUES (?,?,?)",
            key,
        )
        pk = conn.execute(
            "SELECT account_pk FROM dart_account"
            " WHERE account_id=? AND account_nm=? AND account_detail=?",
            key,
        ).fetchone()[0]
        cache[key] = pk
    return pk


# --- dart_financial_row (fnlttSinglAcntAll.json): append on genuinely new data ---


def load_financials(
    conn: sqlite3.Connection,
    *,
    corp_code: str,
    bsns_year: str,
    reprt_code: str,
    fs_div: str,
    rows: list[Row],
    api_status: str | None,
    api_message: str | None,
    fetched_at: str | None = None,
    http_status: int | None = None,
    raw_file: str | None = None,
    resume_existing_raw: bool = True,
) -> tuple[int, int]:
    """Insert one financial fetch attempt and its response rows.

    Two different questions get two different answers here:
    - "Can calling the API again for the same params return different
      content?" Yes (a correction) - so params alone never block a live call
      (see the partial index on `fetch` and this function's lack of a
      params-based dedup).
    - "Does reloading the exact same already-saved raw file need to insert
      again?" No - a saved raw file's bytes never change, so re-loading it
      (e.g. replaying the bulk `--fresh` reload) must be a no-op. That is
      what the ``raw_file`` lookup below guards.

    ``resume_existing_raw`` is for offline raw-file reload: it skips a raw
    path already normalized.  Live callers must set it false, because every
    API response is a query attempt even when it references an already
    preserved byte-identical raw payload.

    Returns (fetch_id, rows_written). ``rows_written`` is 0 on a resume-skip.
    """
    with conn:
        if resume_existing_raw and raw_file is not None:
            existing = conn.execute(
                "SELECT id FROM fetch WHERE source='dart'"
                " AND endpoint='fnlttSinglAcntAll.json' AND raw_file = ?",
                (raw_file,),
            ).fetchone()
            if existing is not None:
                return int(existing[0]), 0
        fetch_id = _record_fetch(
            conn,
            endpoint="fnlttSinglAcntAll.json",
            params={
                "corp_code": corp_code,
                "bsns_year": bsns_year,
                "reprt_code": reprt_code,
                "fs_div": fs_div,
            },
            row_count=len(rows),
            fetched_at=fetched_at,
            http_status=http_status,
            api_status=api_status,
            api_message=api_message,
            raw_file=raw_file,
            upsert=False,
        )
        if rows:
            cache: AccountCache = {}
            columns = ", ".join(
                c for c in FINANCIAL_COLUMNS if c not in _ACCOUNT_COLUMNS
            )
            placeholders = ", ".join("?" * (len(FINANCIAL_COLUMNS) - 3))
            conn.executemany(
                f"""
                INSERT INTO dart_financial_row
                    (fetch_id, response_pos, fs_div, account_pk, {columns})
                VALUES (?, ?, ?, ?, {placeholders})
                """,
                [
                    (
                        fetch_id,
                        pos,
                        fs_div,
                        account_pk_for(
                            conn,
                            cache,
                            row.get("account_id"),
                            row.get("account_nm"),
                            row.get("account_detail"),
                        ),
                        *(
                            row.get(c)
                            for c in FINANCIAL_COLUMNS
                            if c not in _ACCOUNT_COLUMNS
                        ),
                    )
                    for pos, row in enumerate(rows)
                ],
            )
    return fetch_id, len(rows)


def known_rcept_no(
    conn: sqlite3.Connection, corp_code: str, bsns_year: str, reprt_code: str
) -> set[str]:
    """rcept_no values already stored for this (corp, year, report) - the
    application-level resume check that replaces the fetch UNIQUE constraint
    for this one endpoint."""
    return {
        row[0]
        for row in conn.execute(
            "SELECT DISTINCT rcept_no FROM dart_financial_row"
            " WHERE corp_code = ? AND bsns_year = ? AND reprt_code = ? AND rcept_no IS NOT NULL",
            (corp_code, bsns_year, reprt_code),
        )
    }
