"""mystock data-pipeline CLI.

    mystock krx update                                  live fetch, last loaded day -> today
    mystock krx replace --from D --to D                 live re-fetch a window (disabled)
    mystock krx index-update                            index prices, watermark -> today
    mystock krx index-backfill --from D --to D          index prices, explicit window
    mystock krx bond-update                             KTB yields, watermark -> today
    mystock krx bond-backfill --from D --to D           KTB yields, explicit window
    mystock dart reload                                 rebuild L1a from raw files
    mystock dart backfill --year Y [--max-calls N]      live financials backfill
    mystock dart dividends --year Y [--max-calls N]     live dividend (alotMatter) collection
    mystock dart filings --from D --to D [--max-calls N] live filing-list collection
    mystock dart filings-update [--max-calls N]         watermark (MAX(rcept_dt)) -> today
    mystock dart reconcile --year Y [--strict]          diagnose filing/financial coverage
    mystock l1b build                                   derive prefix-free L1b from L1a
    mystock l2a run                                     reconcile the active current snapshot
    mystock l2a build-candidate                         create layer2a.next.db once
    mystock status                                      inspect layer1a.db

``krx update`` fetches straight into the DB - no raw file is written, and each
market-day is verified against the DB right after it is written (see
``mystock.l1a.krx.load.verify_day``). It starts from the last date
already in ``krx_daily_quote`` (inclusive - a prior run dying mid-day still
gets closed for free since load_day upserts).

``krx replace`` re-fetches an explicit date window live and is intentionally
disabled by default (see ``_KRX_REPLACE_ENABLED`` below) - too destructive to
trigger by accident.

``krx index-update``/``krx index-backfill`` collect index daily prices
(idx/kospi_dd_trd, idx/kosdaq_dd_trd) for both index families. Every response
is first preserved as ``IDX_<INDEX>_<yyyymmdd>.json.gz`` under the KRX raw
directory, then loaded into ``krx_index_daily`` and verified in place.
``index-update`` starts from MAX(bas_dd) (inclusive) in that table.

``krx bond-update``/``krx bond-backfill`` collect government-bond daily
prices/yields (bon/kts_bydd_trd, 국채전문유통시장). Every response is first
preserved as ``BOND_KTS_<yyyymmdd>.json.gz`` under the KRX raw directory,
then loaded into ``krx_bond_daily`` and verified in place. ``bond-update``
starts from MAX(bas_dd) (inclusive) in that table.

``dart backfill`` falls back from DART_API_KEY to DART_API_KEY_2 (if set) the
moment the first key reports its daily quota exhausted (020); already-settled
combinations are skipped for free on rerun (see
``mystock.l1a.dart.backfill``'s docstring), which is what makes a
multi-day backfill just "run the same command again tomorrow".

``dart filings-update`` is the watermark-driven "update" for the filing list
only: MAX(rcept_dt) (inclusive) to today, safe to run unattended because
dart_filing rows are keyed by the immutable, globally-unique rcept_no (an
overlapping re-fetch is a harmless no-op insert - see load_filing_page).
It intentionally does NOT treat a newly discovered correction filing as a
financial-statement re-fetch trigger.  Filing history is not evidence that
the financial API payload changed.  ``dart reconcile`` reports only payload
freshness proof failures; ``refetch-stale`` acts on those explicit L1a
findings rather than on a newer filing receipt.

``dart dividends`` collects alotMatter.json (annual report 11011 only) for the
same listed universe ``dart backfill`` uses, with the same DART_API_KEY ->
DART_API_KEY_2 quota fallback. A 013 no-data call still settles the
(corp, year) combo, so a rerun skips every settled corp without a call.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from collections.abc import Callable
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from mystock.config import Settings
from mystock.l1a.dart import raw as dart_raw
from mystock.l1a.dart.backfill import BackfillResult, backfill_year, refetch_stale
from mystock.l1a.dart.client import (
    COMPANY_FIELDS,
    DIVIDEND_FIELDS,
    FILING_FIELDS,
    FINANCIAL_FIELDS,
    DartClient,
    parse_corp_list_zip,
    parse_envelope,
    parse_flat_envelope,
    parse_list_envelope,
)
from mystock.l1a.dart.dividends import (
    ANNUAL_REPORT_CODE,
    DividendCollectionResult,
    collect_dividends,
)
from mystock.l1a.dart.filings import FilingCollectionResult, collect_filings
from mystock.l1a.dart.load import (
    load_company,
    load_corp_list,
    load_dividends,
    load_filing_page,
    load_financials,
)
from mystock.l1a.dart.reconcile import (
    ReconciliationResult,
    financial_freshness_audit,
    reconcile_year,
)
from mystock.l1a.dart.verify import verify_all
from mystock.l1a.krx import raw as krx_raw
from mystock.l1a.krx.bond import load_bond_day, verify_bond_day
from mystock.l1a.krx.bond import raw_path as bond_raw_path
from mystock.l1a.krx.client import MARKETS, KrxAuthError, KrxClient, KrxError
from mystock.l1a.krx.index import load_index_day, verify_index_day
from mystock.l1a.krx.index import raw_path as index_raw_path
from mystock.l1a.krx.load import load_day, verify_day
from mystock.l1b import attached_layer1a
from mystock.l1b.accounts import derive_accounts
from mystock.l1b.beta import derive_stock_beta
from mystock.l1b.corporation import derive_corporation
from mystock.l1b.dividend import derive_dividend
from mystock.l1b.filing import derive_filing
from mystock.l1b.fiscal_calendar import derive_fiscal_calendar
from mystock.l1b.identity_audit import derive_identity_audit
from mystock.l1b.index_daily import derive_index_daily
from mystock.l1b.market_cap import derive_market_cap
from mystock.l1b.price import derive_price
from mystock.l1b.rates import derive_rate_daily
from mystock.l2a.publisher import ReconcileResult
from mystock.l2a.reports import (
    iso_timestamp,
    reserve_report,
    safe_error_message,
    utcnow,
)
from mystock.l2a.runner import build_layer2a_candidate, run_layer2a
from mystock.manage.connection import assert_layer1b_a2_schema, open_layer1a, open_layer1b

KST = ZoneInfo("Asia/Seoul")

# Flip to True to let "krx replace" actually run - see module docstring.
_KRX_REPLACE_ENABLED = True
_DART_VERIFY_GROUPS = frozenset({"corp", "company", "financials"})


def _dart_verify_skip(value: str) -> frozenset[str]:
    groups = frozenset(part.strip() for part in value.split(",") if part.strip())
    unknown = groups - _DART_VERIFY_GROUPS
    if unknown:
        allowed = ",".join(sorted(_DART_VERIFY_GROUPS))
        raise argparse.ArgumentTypeError(
            f"unknown DART verification group: {','.join(sorted(unknown))}; allowed: {allowed}"
        )
    return groups


def _cmd_dart_verify(args: argparse.Namespace) -> int:
    return 0 if verify_all(Settings(), args.skip) else 1


def _iso_date(text: str) -> date:
    return datetime.strptime(text, "%Y-%m-%d").date()


def _last_loaded_krx_date(conn) -> date | None:
    """MAX(bas_dd) already in krx_daily_quote, or None for an empty database."""
    row = conn.execute("SELECT MAX(bas_dd) AS bas_dd FROM krx_daily_quote").fetchone()
    text = row["bas_dd"] if row else None
    if text is None:
        return None
    return date(int(text[:4]), int(text[4:6]), int(text[6:8]))


def _fetch_and_load_krx_day(conn, client: KrxClient, day: date) -> int:
    """One trading day, both markets, memory to DB - no file written. Returns
    rows written (0 on a holiday). Raises if the DB doesn't match what was
    just fetched (verified in place, not as a separate offline pass)."""
    written = 0
    for market in MARKETS:
        response = client.fetch_day(market, day)
        _, rows_written = load_day(
            conn,
            market=market,
            bas_dd=day,
            endpoint=response.endpoint,
            params=response.params,
            rows=response.rows,
            fetched_at=response.fetched_at,
            http_status=response.http_status,
        )
        problems = verify_day(conn, market, day, response.rows)
        if problems:
            raise RuntimeError(
                f"{market} {day}: DB does not match the fetch that just wrote it"
                f" ({len(problems)} problems): {problems[:5]}"
            )
        written += rows_written
    return written


def _cmd_krx_update(_args: argparse.Namespace) -> int:
    settings = Settings()
    if settings.krx_api_key is None:
        print("KRX_API_KEY가 설정되지 않았습니다 (.env).", file=sys.stderr)
        return 2

    conn = open_layer1a(settings.layer1a_db)
    days = fetches = total_rows = 0
    try:
        start = _last_loaded_krx_date(conn)
        if start is None:
            print("krx_daily_quote가 비어 있습니다 - 갱신할 기준일이 없습니다.", file=sys.stderr)
            print("(처음부터 채우려면 krx replace를 활성화해서 넓은 구간으로 실행하세요.)")
            return 2

        today = datetime.now(KST).date()
        with KrxClient(settings.krx_api_key.get_secret_value()) as client:
            cursor = start
            while cursor <= today:
                written = _fetch_and_load_krx_day(conn, client, cursor)
                days += 1
                fetches += len(MARKETS)
                total_rows += written
                trading = "" if written else " (no trading)"
                print(f"  {cursor}: {written} rows{trading}")
                cursor += timedelta(days=1)
    except KrxAuthError as exc:
        print(f"KRX 인증 실패: {exc}", file=sys.stderr)
        return 2
    except KrxError as exc:
        print(f"KRX 수집 실패: {exc}", file=sys.stderr)
        return 2
    finally:
        conn.close()

    print(f"\n{days} days, {fetches} fetches, {total_rows:,} rows written")
    return 0


def _last_loaded_krx_index_date(conn) -> date | None:
    """MAX(bas_dd) already in krx_index_daily, or None for an empty table."""
    row = conn.execute("SELECT MAX(bas_dd) AS bas_dd FROM krx_index_daily").fetchone()
    text = row["bas_dd"] if row else None
    if text is None:
        return None
    return date(int(text[:4]), int(text[4:6]), int(text[6:8]))


def _fetch_and_load_krx_index_day(conn, client: KrxClient, settings: Settings, day: date) -> int:
    """One trading day, both index families: raw file first, then DB, verified
    in place. Returns rows written (0 on a holiday)."""
    written = 0
    for index in MARKETS:
        response = client.fetch_index(index, day)
        path = index_raw_path(settings.krx_raw_dir, index, day)
        krx_raw.write(path, response.body)
        _, rows_written = load_index_day(
            conn,
            index=index,
            bas_dd=day,
            endpoint=response.endpoint,
            params=response.params,
            rows=response.rows,
            fetched_at=response.fetched_at,
            http_status=response.http_status,
            raw_file=path.relative_to(settings.data_root),
        )
        problems = verify_index_day(conn, index, day, response.rows)
        if problems:
            raise RuntimeError(
                f"{index} index {day}: DB does not match the fetch that just wrote it"
                f" ({len(problems)} problems): {problems[:5]}"
            )
        written += rows_written
    return written


def _run_krx_index_window(start: date, end: date) -> int:
    settings = Settings()
    if settings.krx_api_key is None:
        print("KRX_API_KEY가 설정되지 않았습니다 (.env).", file=sys.stderr)
        return 2

    conn = open_layer1a(settings.layer1a_db)
    days = fetches = total_rows = 0
    try:
        with KrxClient(settings.krx_api_key.get_secret_value()) as client:
            cursor = start
            while cursor <= end:
                written = _fetch_and_load_krx_index_day(conn, client, settings, cursor)
                days += 1
                fetches += len(MARKETS)
                total_rows += written
                trading = "" if written else " (no trading)"
                print(f"  {cursor}: {written} rows{trading}")
                cursor += timedelta(days=1)
    except KrxAuthError as exc:
        print(f"KRX 인증 실패: {exc}", file=sys.stderr)
        return 2
    except KrxError as exc:
        print(f"KRX 수집 실패: {exc}", file=sys.stderr)
        return 2
    finally:
        conn.close()

    print(f"\n{days} days, {fetches} fetches, {total_rows:,} rows written")
    return 0


def _cmd_krx_index_update(_args: argparse.Namespace) -> int:
    settings = Settings()
    conn = open_layer1a(settings.layer1a_db)
    try:
        start = _last_loaded_krx_index_date(conn)
    finally:
        conn.close()
    if start is None:
        print("krx_index_daily가 비어 있습니다 - 갱신할 기준일이 없습니다.", file=sys.stderr)
        print("(처음부터 채우려면 krx index-backfill --from --to 로 넓은 구간을 실행하세요.)")
        return 2
    today = datetime.now(KST).date()
    return _run_krx_index_window(start, today)


def _cmd_krx_index_backfill(args: argparse.Namespace) -> int:
    return _run_krx_index_window(args.since, args.to)


def _last_loaded_krx_bond_date(conn) -> date | None:
    """MAX(bas_dd) already in krx_bond_daily, or None for an empty table."""
    row = conn.execute("SELECT MAX(bas_dd) AS bas_dd FROM krx_bond_daily").fetchone()
    text = row["bas_dd"] if row else None
    if text is None:
        return None
    return date(int(text[:4]), int(text[4:6]), int(text[6:8]))


def _fetch_and_load_krx_bond_day(conn, client: KrxClient, settings: Settings, day: date) -> int:
    """One trading day: raw file first, then DB, verified in place. Returns
    rows written (0 on a holiday)."""
    response = client.fetch_bond(day)
    path = bond_raw_path(settings.krx_raw_dir, day)
    krx_raw.write(path, response.body)
    _, written = load_bond_day(
        conn,
        bas_dd=day,
        endpoint=response.endpoint,
        params=response.params,
        rows=response.rows,
        fetched_at=response.fetched_at,
        http_status=response.http_status,
        raw_file=path.relative_to(settings.data_root),
    )
    problems = verify_bond_day(conn, day, response.rows)
    if problems:
        raise RuntimeError(
            f"BOND {day}: DB does not match the fetch that just wrote it"
            f" ({len(problems)} problems): {problems[:5]}"
        )
    return written


def _run_krx_bond_window(start: date, end: date) -> int:
    settings = Settings()
    if settings.krx_api_key is None:
        print("KRX_API_KEY가 설정되지 않았습니다 (.env).", file=sys.stderr)
        return 2

    conn = open_layer1a(settings.layer1a_db)
    days = fetches = total_rows = 0
    try:
        with KrxClient(settings.krx_api_key.get_secret_value()) as client:
            cursor = start
            while cursor <= end:
                written = _fetch_and_load_krx_bond_day(conn, client, settings, cursor)
                days += 1
                fetches += 1
                total_rows += written
                trading = "" if written else " (no trading)"
                print(f"  {cursor}: {written} rows{trading}")
                cursor += timedelta(days=1)
    except KrxAuthError as exc:
        print(f"KRX 인증 실패: {exc}", file=sys.stderr)
        return 2
    except KrxError as exc:
        print(f"KRX 수집 실패: {exc}", file=sys.stderr)
        return 2
    finally:
        conn.close()

    print(f"\n{days} days, {fetches} fetches, {total_rows:,} rows written")
    return 0


def _cmd_krx_bond_update(_args: argparse.Namespace) -> int:
    settings = Settings()
    conn = open_layer1a(settings.layer1a_db)
    try:
        start = _last_loaded_krx_bond_date(conn)
    finally:
        conn.close()
    if start is None:
        print("krx_bond_daily가 비어 있습니다 - 갱신할 기준일이 없습니다.", file=sys.stderr)
        print("(처음부터 채우려면 krx bond-backfill --from --to 로 넓은 구간을 실행하세요.)")
        return 2
    today = datetime.now(KST).date()
    return _run_krx_bond_window(start, today)


def _cmd_krx_bond_backfill(args: argparse.Namespace) -> int:
    return _run_krx_bond_window(args.since, args.to)


def _cmd_krx_replace(args: argparse.Namespace) -> int:
    if not _KRX_REPLACE_ENABLED:
        print("krx replace는 현재 비활성화되어 있습니다 - 코드만 준비된 상태입니다.")
        return 0

    settings = Settings()
    if settings.krx_api_key is None:
        print("KRX_API_KEY가 설정되지 않았습니다 (.env).", file=sys.stderr)
        return 2

    conn = open_layer1a(settings.layer1a_db)
    days = fetches = total_rows = 0
    try:
        with KrxClient(settings.krx_api_key.get_secret_value()) as client:
            cursor = args.since
            while cursor <= args.to:
                written = _fetch_and_load_krx_day(conn, client, cursor)
                days += 1
                fetches += len(MARKETS)
                total_rows += written
                print(f"  {cursor}: {written} rows")
                cursor += timedelta(days=1)
    except KrxAuthError as exc:
        print(f"KRX 인증 실패: {exc}", file=sys.stderr)
        return 2
    except KrxError as exc:
        print(f"KRX 수집 실패: {exc}", file=sys.stderr)
        return 2
    finally:
        conn.close()

    print(f"\n{days} days, {fetches} fetches, {total_rows:,} rows written")
    return 0


def _cmd_dart_reload(_args: argparse.Namespace) -> int:
    settings = Settings()
    conn = open_layer1a(settings.layer1a_db)
    try:
        corp_files = sorted((settings.dart_raw_dir / "corplist").glob("corpCode_*.zip"))
        corp_changed = 0
        for path in corp_files:
            as_of_str = path.stem.removeprefix("corpCode_")
            as_of = date(int(as_of_str[:4]), int(as_of_str[4:6]), int(as_of_str[6:8]))
            entries = parse_corp_list_zip(dart_raw.read_bytes(path))
            _, changed = load_corp_list(
                conn, entries, as_of=as_of, raw_file=str(path.relative_to(settings.data_root))
            )
            corp_changed += changed
        print(f"dart corp: {len(corp_files)} file(s), {corp_changed:,} rows changed")

        company_files = sorted((settings.dart_raw_dir / "company").glob("*.json.gz"))
        for path in company_files:
            corp_code = path.stem.removesuffix(".json")
            status, message, row = parse_flat_envelope(dart_raw.read_gzip(path), COMPANY_FIELDS)
            load_company(
                conn,
                corp_code,
                row,
                as_of=date(2026, 7, 31),  # existing files predate the as_of convention
                api_status=status,
                api_message=message,
                raw_file=str(path.relative_to(settings.data_root)),
            )
        print(f"dart company: {len(company_files)} file(s) loaded")

        fin_files = sorted((settings.dart_raw_dir / "financials").rglob("*.json.gz"))
        fin_rows = 0
        for path in fin_files:
            corp_code, bsns_year, reprt_code, fs_div, _rcept_no = dart_raw.parse_financials_path(
                path
            )
            status, message, rows = parse_envelope(dart_raw.read_gzip(path), FINANCIAL_FIELDS)
            _, written = load_financials(
                conn,
                corp_code=corp_code,
                bsns_year=bsns_year,
                reprt_code=reprt_code,
                fs_div=fs_div,
                rows=rows,
                api_status=status,
                api_message=message,
                raw_file=str(path.relative_to(settings.data_root)),
            )
            fin_rows += written
        print(f"dart financials: {len(fin_files)} file(s), {fin_rows:,} rows (no API calls)")

        dividend_files = sorted((settings.dart_raw_dir / "dividends").rglob("*.json.gz"))
        dividend_rows = 0
        for path in dividend_files:
            corp_code, bsns_year = dart_raw.parse_dividends_path(path)
            status, message, rows = parse_envelope(dart_raw.read_gzip(path), DIVIDEND_FIELDS)
            _, written = load_dividends(
                conn,
                corp_code=corp_code,
                bsns_year=bsns_year,
                reprt_code=ANNUAL_REPORT_CODE,  # only 11011 is ever collected
                rows=rows,
                api_status=status,
                api_message=message,
                raw_file=str(path.relative_to(settings.data_root)),
            )
            dividend_rows += written
        print(
            f"dart dividends: {len(dividend_files)} file(s),"
            f" {dividend_rows:,} rows (no API calls)"
        )

        filing_files = sorted((settings.dart_raw_dir / "filings").rglob("*.json.gz"))
        filing_rows = 0
        for path in filing_files:
            window = path.parent.name.split("_", 1)
            stem = path.name.removesuffix(".json.gz")
            page_text = stem.removeprefix("page_").split("_", 1)[0]
            if len(window) != 2 or not page_text.isdigit():
                continue
            bgn_de, end_de = window
            page_no = int(page_text)
            pblntf_ty = "A" if path.parent.parent.name == "regular" else None
            status, message, rows, _total_count, _total_page = parse_list_envelope(
                dart_raw.read_gzip(path), FILING_FIELDS
            )
            _, inserted = load_filing_page(
                conn,
                rows,
                bgn_de=bgn_de,
                end_de=end_de,
                page_no=page_no,
                page_count=100,
                corp_code=None,
                last_reprt_at=None,
                pblntf_ty=pblntf_ty,
                api_status=status,
                api_message=message,
                raw_file=str(path.relative_to(settings.data_root)),
            )
            filing_rows += inserted
        print(f"dart filings: {len(filing_files)} file(s), {filing_rows:,} new filings")
    finally:
        conn.close()
    return 0


def _cmd_dart_backfill(args: argparse.Namespace) -> int:
    settings = Settings()
    keys = [k for k in (settings.dart_api_key, settings.dart_api_key_2) if k is not None]
    if not keys:
        print("DART_API_KEY가 설정되지 않았습니다 (.env).", file=sys.stderr)
        return 2

    report_codes = tuple(args.report_codes.split(","))
    conn = open_layer1a(settings.layer1a_db)
    combined = BackfillResult()
    try:
        for key_index, key in enumerate(keys, start=1):
            remaining = None if args.max_calls is None else args.max_calls - combined.calls_made
            if remaining is not None and remaining <= 0:
                break
            with DartClient(key.get_secret_value()) as client:
                result = backfill_year(
                    conn,
                    client,
                    settings.dart_raw_dir,  # financials_path() appends "financials/" itself
                    settings.data_root,
                    bsns_year=args.year,
                    report_codes=report_codes,
                    max_calls=remaining,
                )
            combined.combos_checked = max(combined.combos_checked, result.combos_checked)
            combined.combos_skipped_have_data = result.combos_skipped_have_data
            combined.calls_made += result.calls_made
            combined.reports_filled += result.reports_filled
            if not result.quota_exhausted:
                combined.quota_exhausted = False
                break
            combined.quota_exhausted = True
            if key_index < len(keys):
                print(f"  key {key_index} quota exhausted, switching to key {key_index + 1}")
    finally:
        conn.close()

    print(
        f"\n{args.year}: {combined.combos_checked} combos checked,"
        f" {combined.combos_skipped_have_data} already had data,"
        f" {combined.calls_made} API calls made,"
        f" {combined.reports_filled} reports newly filled"
        f"{' (all configured keys exhausted)' if combined.quota_exhausted else ''}"
    )
    return 0


def _cmd_dart_dividends(args: argparse.Namespace) -> int:
    settings = Settings()
    keys = [k for k in (settings.dart_api_key, settings.dart_api_key_2) if k is not None]
    if not keys:
        print("DART_API_KEY가 설정되지 않았습니다 (.env).", file=sys.stderr)
        return 2

    conn = open_layer1a(settings.layer1a_db)
    combined = DividendCollectionResult()
    try:
        for key_index, key in enumerate(keys, start=1):
            remaining = None if args.max_calls is None else args.max_calls - combined.calls_made
            if remaining is not None and remaining <= 0:
                break
            with DartClient(key.get_secret_value()) as client:
                result = collect_dividends(
                    conn,
                    client,
                    settings.dart_raw_dir,  # dividends_path() appends "dividends/" itself
                    settings.data_root,
                    bsns_year=args.year,
                    max_calls=remaining,
                )
            combined.combos_checked = max(combined.combos_checked, result.combos_checked)
            combined.combos_skipped_settled = result.combos_skipped_settled
            combined.calls_made += result.calls_made
            combined.corps_with_data += result.corps_with_data
            combined.rows_loaded += result.rows_loaded
            if not result.quota_exhausted:
                combined.quota_exhausted = False
                break
            combined.quota_exhausted = True
            if key_index < len(keys):
                print(f"  key {key_index} quota exhausted, switching to key {key_index + 1}")
    finally:
        conn.close()

    if combined.rows_loaded > 0:
        l1b_conn = open_layer1b(settings.layer1b_db)
        try:
            derived = derive_dividend(l1b_conn, settings.layer1a_db)
            print(f"  l1b dividend derived: {derived:,} rows")
        finally:
            l1b_conn.close()

    print(
        f"\n{args.year} dividends: {combined.combos_checked} corps checked,"
        f" {combined.combos_skipped_settled} already settled,"
        f" {combined.calls_made} API calls made,"
        f" {combined.corps_with_data} corps with dividend data"
        f" ({combined.rows_loaded:,} rows)"
        f"{' (all configured keys exhausted)' if combined.quota_exhausted else ''}"
    )
    return 0


def _collect_filings_with_keys(
    conn,
    settings: Settings,
    *,
    start: date,
    end: date,
    max_calls: int | None,
    regular_only: bool,
) -> FilingCollectionResult:
    """Drive ``collect_filings`` across configured keys, falling over to the
    next key the moment one reports its daily quota exhausted - same
    fallback shape as ``dart backfill``."""
    keys = [k for k in (settings.dart_api_key, settings.dart_api_key_2) if k is not None]
    combined = FilingCollectionResult()
    resume_from: tuple[int, int] | None = None
    for key_index, key in enumerate(keys, start=1):
        remaining = None if max_calls is None else max_calls - combined.calls_made
        if remaining is not None and remaining <= 0:
            break
        with DartClient(key.get_secret_value()) as client:
            result = collect_filings(
                conn,
                client,
                settings.dart_raw_dir,
                settings.data_root,
                start=start,
                end=end,
                max_calls=remaining,
                resume_from=resume_from,
                pblntf_ty="A" if regular_only else None,
            )
        combined.windows = max(combined.windows, result.windows)
        combined.calls_made += result.calls_made
        combined.pages_loaded += result.pages_loaded
        combined.filings_inserted += result.filings_inserted
        combined.quota_exhausted = result.quota_exhausted
        if result.complete:
            break
        if (
            result.quota_exhausted
            and result.next_window_index is not None
            and key_index < len(keys)
        ):
            resume_from = (result.next_window_index, result.next_page_no or 1)
            print(f"  key {key_index} quota exhausted, switching to key {key_index + 1}")
        else:
            break
    return combined


def _cmd_dart_filings(args: argparse.Namespace) -> int:
    settings = Settings()
    if not (settings.dart_api_key or settings.dart_api_key_2):
        print("DART_API_KEY가 설정되지 않았습니다 (.env).", file=sys.stderr)
        return 2

    conn = open_layer1a(settings.layer1a_db)
    try:
        combined = _collect_filings_with_keys(
            conn,
            settings,
            start=args.start,
            end=args.end,
            max_calls=args.max_calls,
            regular_only=args.regular_only,
        )
    finally:
        conn.close()

    print(
        f"\nfilings: {combined.windows} windows, {combined.calls_made} API calls,"
        f" {combined.pages_loaded} pages, {combined.filings_inserted:,} new filings"
        f"{' (regular disclosures only)' if args.regular_only else ''}"
        f"{' (all configured keys exhausted)' if combined.quota_exhausted else ''}"
    )
    return 0


def _last_filing_watermark(conn) -> date | None:
    """MAX(rcept_dt) already in dart_filing, or None for an empty table."""
    row = conn.execute("SELECT MAX(rcept_dt) AS rcept_dt FROM dart_filing").fetchone()
    text = row["rcept_dt"] if row else None
    if text is None:
        return None
    return date(int(text[:4]), int(text[4:6]), int(text[6:8]))


def _cmd_dart_filings_update(args: argparse.Namespace) -> int:
    """Watermark-driven incremental collection: MAX(rcept_dt) (inclusive) to
    today. Safe to run unattended - ``dart_filing`` rows are keyed by the
    immutable, globally-unique ``rcept_no`` (INSERT ... ON CONFLICT DO
    NOTHING, see load_filing_page), so re-touching the watermark day can only
    add rows already-seen filings are never rewritten. This command does not
    turn a newly discovered filing correction into a financial re-fetch;
    only a ``dart reconcile`` payload-freshness finding can do that.
    """
    settings = Settings()
    if not (settings.dart_api_key or settings.dart_api_key_2):
        print("DART_API_KEY가 설정되지 않았습니다 (.env).", file=sys.stderr)
        return 2

    conn = open_layer1a(settings.layer1a_db)
    try:
        start = _last_filing_watermark(conn)
        if start is None:
            print("dart_filing이 비어 있습니다 - 갱신할 워터마크가 없습니다.", file=sys.stderr)
            print("(처음부터 채우려면 dart filings --from --to 를 넓은 구간으로 실행하세요.)")
            return 2

        today = datetime.now(KST).date()
        if start > today:
            print(f"워터마크({start})가 오늘({today})보다 미래입니다 - 갱신할 것이 없습니다.")
            return 0

        print(f"watermark: {start} (MAX(rcept_dt) in dart_filing, inclusive)")
        combined = _collect_filings_with_keys(
            conn, settings, start=start, end=today, max_calls=args.max_calls, regular_only=False
        )
    finally:
        conn.close()

    print(
        f"\nfilings update: {start} ~ {today}, {combined.windows} windows,"
        f" {combined.calls_made} API calls, {combined.pages_loaded} pages,"
        f" {combined.filings_inserted:,} new filings"
        f"{' (all configured keys exhausted)' if combined.quota_exhausted else ''}"
    )
    return 0


def _print_reconcile_sample(result: ReconciliationResult, sample_size: int = 10) -> None:
    print(f"  finance -> filing missing: {result.missing_count:,}")
    for item in result.missing_finance_filings[:sample_size]:
        print(
            f"    {item.rcept_no} corp={item.corp_code or '-'}"
            f" year={item.bsns_year or '-'} report={item.reprt_code or '-'}"
        )
    print(f"  regular filing -> finance absent: {result.regular_missing_count:,}")
    for item in result.missing_regular_finance[:sample_size]:
        alternate = item.alternate_financial_rcept_no or "-"
        print(
            f"    {item.rcept_no} corp={item.corp_code} report={item.reprt_code}"
            f" {'correction' if item.is_correction else 'original'}"
            f" listed_backfill={'yes' if item.listed_backfill_eligible else 'no'}"
            f" alternate={alternate}"
        )


def _cmd_dart_reconcile(args: argparse.Namespace) -> int:
    settings = Settings()
    conn = open_layer1a(settings.layer1a_db)
    try:
        result = reconcile_year(conn, args.year)
        freshness = financial_freshness_audit(conn, args.year)
    finally:
        conn.close()

    print(f"DART reconcile {args.year}: {result.financial_count:,} distinct financial receipts")
    _print_reconcile_sample(result)
    print(f"  financial freshness blocks: {len(freshness):,}")
    for item in freshness[:10]:
        print(
            f"    corp={item.corp_code} report={item.reprt_code}"
            f" fs_div={item.fs_div} fetch={item.fetch_id} reason={item.reason_code}"
        )
    if args.strict and result.missing_count:
        print("strict: finance -> filing mismatches found", file=sys.stderr)
        return 1
    return 0


def _cmd_dart_refetch_stale(args: argparse.Namespace) -> int:
    settings = Settings()
    keys = [k for k in (settings.dart_api_key, settings.dart_api_key_2) if k is not None]
    if not keys:
        print("DART_API_KEY가 설정되지 않았습니다 (.env).", file=sys.stderr)
        return 2

    conn = open_layer1a(settings.layer1a_db)
    try:
        initial_stale = financial_freshness_audit(conn, args.year)
        print(f"{args.year}: {len(initial_stale)} freshness-blocked combo(s) to refetch")
        combined = BackfillResult()
        for key_index, key in enumerate(keys, start=1):
            # Recompute from the DB (not from the previous key's leftover
            # list) so a combo a quota-exhausted key never got to isn't
            # dropped for the rest of this run.
            remaining_stale = financial_freshness_audit(conn, args.year)
            if not remaining_stale:
                break
            if args.max_calls is None:
                remaining_calls = None
            else:
                remaining_calls = args.max_calls - combined.calls_made
            if remaining_calls is not None and remaining_calls <= 0:
                break
            with DartClient(key.get_secret_value()) as client:
                result = refetch_stale(
                    conn,
                    client,
                    settings.dart_raw_dir,
                    settings.data_root,
                    stale=remaining_stale,
                    max_calls=remaining_calls,
                )
            combined.combos_checked += result.combos_checked
            combined.calls_made += result.calls_made
            combined.reports_filled += result.reports_filled
            combined.quota_exhausted = result.quota_exhausted
            if result.quota_exhausted and key_index < len(keys):
                print(f"  key {key_index} quota exhausted, switching to key {key_index + 1}")
            elif not result.quota_exhausted:
                break
    finally:
        conn.close()

    print(
        f"\nrefetch-stale {args.year}: {combined.combos_checked} combo(s) checked,"
        f" {combined.calls_made} API calls, {combined.reports_filled} reports (re)filled"
        f"{' (all configured keys exhausted)' if combined.quota_exhausted else ''}"
    )
    return 0


_L1B_STEPS = {
    "corp": derive_corporation,
    "price": derive_price,
    "fiscal_calendar": lambda conn, path, *, commit: (
        derive_fiscal_calendar(conn, path, commit=commit).confirmed
    ),
    "identity_audit": lambda conn, path, *, commit: (
        derive_identity_audit(conn, path, commit=commit).quarantined_cells
    ),
    "filing": derive_filing,
    "accounts": derive_accounts,
    "market_cap": derive_market_cap,
    "index_daily": derive_index_daily,
    "dividend": derive_dividend,
    "beta": derive_stock_beta,
    "rate_daily": derive_rate_daily,
}


def _cmd_l1b_build(args: argparse.Namespace) -> int:
    settings = Settings()
    steps = args.only.split(",") if args.only else list(_L1B_STEPS)
    unknown = [step for step in steps if step not in _L1B_STEPS]
    if unknown:
        print(f"알 수 없는 --only 값: {unknown} (선택 가능: {list(_L1B_STEPS)})", file=sys.stderr)
        return 2

    conn = open_layer1b(settings.layer1b_db)
    try:
        assert_layer1b_a2_schema(conn)
        results: list[tuple[str, int]] = []
        with attached_layer1a(conn, settings.layer1a_db):
            conn.execute("BEGIN IMMEDIATE")
            try:
                for step in steps:
                    step_fn = _L1B_STEPS[step]
                    if step in {"price", "market_cap", "beta"}:
                        written = step_fn(
                            conn,
                            settings.layer1a_db,
                            commit=False,
                            full=getattr(args, "full", False),
                        )
                    else:
                        written = step_fn(conn, settings.layer1a_db, commit=False)
                    results.append((step, written))
            except Exception:
                conn.rollback()
                raise
            else:
                conn.commit()
        for step, written in results:
            print(f"  {step}: {written:,} rows")
    finally:
        conn.close()
    return 0


def _cmd_l1b_fiscal_calendar(_args: argparse.Namespace) -> int:
    settings = Settings()
    conn = open_layer1b(settings.layer1b_db)
    try:
        result = derive_fiscal_calendar(conn, settings.layer1a_db)
    finally:
        conn.close()
    print(f"fiscal calendar: {result.confirmed:,}/{result.target_cells:,} cells confirmed")
    print(f"  annual_report   : {result.annual_report:,}")
    print(f"  carried_forward : {result.carried_forward:,}")
    print(f"  unresolved      : {result.unresolved:,}")
    return 0


def _cmd_l1b_identity_audit(_args: argparse.Namespace) -> int:
    settings = Settings()
    conn = open_layer1b(settings.layer1b_db)
    try:
        result = derive_identity_audit(conn, settings.layer1a_db)
    finally:
        conn.close()
    print(f"identity audit: {result.quarantined_cells:,}/{result.target_cells:,} cells recorded")
    print(
        "  calculation eligibility: fiscal_period identity_status is resolved; "
        "quarantine flags remain diagnostic evidence"
    )
    print(f"  차단: {result.blocked_cells:,} / 경고: {result.warning_cells:,}")
    print("  by reason:")
    for reason, count in result.by_reason.items():
        print(f"    {reason:<20} {count:,}")
    return 0


def _cmd_status(_args: argparse.Namespace) -> int:
    settings = Settings()
    conn = open_layer1a(settings.layer1a_db)
    try:
        fetches = conn.execute("SELECT COUNT(*) FROM fetch").fetchone()[0]
        empty = conn.execute("SELECT COUNT(*) FROM fetch WHERE row_count = 0").fetchone()[0]
        quotes = conn.execute("SELECT COUNT(*) FROM krx_daily_quote").fetchone()[0]
        span = conn.execute(
            "SELECT MIN(bas_dd), MAX(bas_dd), COUNT(DISTINCT bas_dd),"
            " COUNT(DISTINCT isu_cd) FROM krx_daily_quote"
        ).fetchone()
        index_rows = conn.execute("SELECT COUNT(*) FROM krx_index_daily").fetchone()[0]
        index_span = conn.execute(
            "SELECT MIN(bas_dd), MAX(bas_dd), COUNT(DISTINCT bas_dd),"
            " COUNT(DISTINCT idx_nm) FROM krx_index_daily"
        ).fetchone()
        corp = conn.execute("SELECT COUNT(*) FROM dart_corp").fetchone()[0]
        company = conn.execute("SELECT COUNT(*) FROM dart_company").fetchone()[0]
        financial = conn.execute("SELECT COUNT(*) FROM dart_financial_row").fetchone()[0]
        dividend = conn.execute("SELECT COUNT(*) FROM dart_dividend").fetchone()[0]
        filing = conn.execute("SELECT COUNT(*) FROM dart_filing").fetchone()[0]
        filing_fetches = conn.execute(
            "SELECT COUNT(*) FROM fetch WHERE source='dart' AND endpoint='list.json'"
        ).fetchone()[0]
    finally:
        conn.close()

    print(f"layer1a.db: {settings.layer1a_db}")
    print(f"  fetch          : {fetches:,} ({empty:,} with row_count=0)")
    print(f"  krx quotes     : {quotes:,}")
    if span[0]:
        print(f"  date range     : {span[0]} ~ {span[1]}  ({span[2]:,} days)")
        print(f"  issues         : {span[3]:,}")
    print(f"  krx indices    : {index_rows:,}")
    if index_span[0]:
        print(f"  index range    : {index_span[0]} ~ {index_span[1]}  ({index_span[2]:,} days)")
        print(f"  index names    : {index_span[3]:,}")
    print(f"  dart corp      : {corp:,}")
    print(f"  dart company   : {company:,}")
    print(f"  dart financial : {financial:,}")
    print(f"  dart dividend  : {dividend:,}")
    print(f"  dart filing    : {filing:,} ({filing_fetches:,} list.json pages fetched)")
    return 0


def _problem(error: Exception) -> dict[str, str]:
    error_code = getattr(error, "code", None)
    if error_code is not None:
        code = str(error_code)
    elif isinstance(error, sqlite3.Error):
        code = "sqlite_error"
    else:
        code = "unexpected_error"
    problem = {"code": code, "message": safe_error_message(error)}
    for attribute, field in (
        ("indicator_code", "indicator"),
        ("corp_code", "corporation"),
        ("period_end", "period"),
    ):
        value = getattr(error, attribute, None)
        if value is not None:
            problem[field] = str(value)
    return problem


def _execute_l2a(
    command: str,
    operation: Callable[[Settings], ReconcileResult],
) -> int:
    settings = Settings()
    report = reserve_report(settings.logs_dir)
    started = utcnow()
    try:
        result = operation(settings)
    except Exception as error:
        report.write(
            {
                "command": command,
                "started_at": iso_timestamp(started),
                "finished_at": iso_timestamp(utcnow()),
                "outcome": "fail",
                "problem": _problem(error),
            }
        )
        code = _problem(error)["code"]
        print(f"fail code={code} report={report.path}")
        return 1
    total = sum(result.status_counts.values())
    report.write(
        {
            "command": command,
            "started_at": iso_timestamp(started),
            "finished_at": iso_timestamp(utcnow()),
            "outcome": "success",
            "total": total,
            "inserted": result.inserted,
            "updated": result.updated,
            "unchanged": result.unchanged,
            "deleted": result.deleted,
            "status_counts": result.status_counts,
        }
    )
    print(
        f"success total={total} inserted={result.inserted} "
        f"updated={result.updated} unchanged={result.unchanged} "
        f"deleted={result.deleted} report={report.path}"
    )
    return 0


def _cmd_l2a_run(_args: argparse.Namespace) -> int:
    return _execute_l2a("l2a run", run_layer2a)


def _cmd_l2a_build_candidate(_args: argparse.Namespace) -> int:
    return _execute_l2a(
        "l2a build-candidate",
        lambda settings: build_layer2a_candidate(
            settings.layer1b_next_db,
            settings.layer2a_next_db,
        ),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mystock", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    krx = sub.add_parser("krx", help="KRX OpenAPI 일별 시세")
    krx_sub = krx.add_subparsers(dest="krx_command", required=True)

    update = krx_sub.add_parser("update", help="마지막 적재일(포함)부터 오늘까지 라이브 갱신")
    update.set_defaults(func=_cmd_krx_update)

    replace = krx_sub.add_parser("replace", help="지정 구간 라이브 재적재 (현재 비활성화)")
    replace.add_argument("--from", dest="since", required=True, type=_iso_date, help="시작일")
    replace.add_argument("--to", required=True, type=_iso_date, help="종료일")
    replace.set_defaults(func=_cmd_krx_replace)

    index_update = krx_sub.add_parser(
        "index-update", help="지수 일별시세: 마지막 적재일(포함)부터 오늘까지 라이브 갱신"
    )
    index_update.set_defaults(func=_cmd_krx_index_update)

    index_backfill = krx_sub.add_parser(
        "index-backfill", help="지수 일별시세: 지정 구간 라이브 수집"
    )
    index_backfill.add_argument(
        "--from", dest="since", required=True, type=_iso_date, help="시작일"
    )
    index_backfill.add_argument("--to", required=True, type=_iso_date, help="종료일")
    index_backfill.set_defaults(func=_cmd_krx_index_backfill)

    bond_update = krx_sub.add_parser(
        "bond-update", help="국채 수익률: 마지막 적재일(포함)부터 오늘까지 라이브 갱신"
    )
    bond_update.set_defaults(func=_cmd_krx_bond_update)

    bond_backfill = krx_sub.add_parser(
        "bond-backfill", help="국채 수익률: 지정 구간 라이브 수집"
    )
    bond_backfill.add_argument(
        "--from", dest="since", required=True, type=_iso_date, help="시작일"
    )
    bond_backfill.add_argument("--to", required=True, type=_iso_date, help="종료일")
    bond_backfill.set_defaults(func=_cmd_krx_bond_backfill)

    dart = sub.add_parser("dart", help="DART OpenAPI 기업목록·프로필·재무제표")
    dart_sub = dart.add_subparsers(dest="dart_command", required=True)

    dart_reload = dart_sub.add_parser(
        "reload",
        help="원본 파일에서 L1a 재적재 (corp/company/financials/filings/dividends, API 호출 없음)",
    )
    dart_reload.set_defaults(func=_cmd_dart_reload)

    dart_backfill = dart_sub.add_parser(
        "backfill", help="상장사 재무제표 라이브 백필 (쿼터 소진 시 2차 키로 자동 전환)"
    )
    dart_backfill.add_argument("--year", default="2025", help="bsns_year (default 2025)")
    dart_backfill.add_argument(
        "--max-calls", type=int, default=None, help="cap TOTAL API calls this run (all keys)"
    )
    dart_backfill.add_argument(
        "--report-codes", default="11011,11012,11013,11014", help="comma-separated"
    )
    dart_backfill.set_defaults(func=_cmd_dart_backfill)

    dart_dividends = dart_sub.add_parser(
        "dividends",
        help="상장사 배당(alotMatter, 사업보고서) 라이브 수집 (쿼터 소진 시 2차 키 자동 전환)",
    )
    dart_dividends.add_argument("--year", required=True, help="bsns_year (예: 2024)")
    dart_dividends.add_argument(
        "--max-calls", type=int, default=None, help="cap TOTAL API calls this run (all keys)"
    )
    dart_dividends.set_defaults(func=_cmd_dart_dividends)

    dart_filings = dart_sub.add_parser(
        "filings", help="DART list.json 공시목록을 기간별로 수집 (3개월 창·페이지 순회)"
    )
    dart_filings.add_argument("--from", dest="start", required=True, type=_iso_date, help="시작일")
    dart_filings.add_argument("--to", dest="end", required=True, type=_iso_date, help="종료일")
    dart_filings.add_argument(
        "--max-calls", type=int, default=None, help="이번 실행의 총 API 호출 상한 (모든 키 합산)"
    )
    dart_filings.add_argument(
        "--regular-only",
        action="store_true",
        help="정기공시(A: 사업·반기·분기 및 그 정정)만 수집",
    )
    dart_filings.set_defaults(func=_cmd_dart_filings)

    dart_filings_update = dart_sub.add_parser(
        "filings-update",
        help="dart_filing의 MAX(rcept_dt)(포함)부터 오늘까지 워터마크 기반 자동 수집",
    )
    dart_filings_update.add_argument(
        "--max-calls", type=int, default=None, help="이번 실행의 총 API 호출 상한 (모든 키 합산)"
    )
    dart_filings_update.set_defaults(func=_cmd_dart_filings_update)

    dart_reconcile = dart_sub.add_parser(
        "reconcile", help="재무제표 receipt와 list.json 공시 수집 범위 진단"
    )
    dart_reconcile.add_argument("--year", required=True, help="bsns_year (예: 2025)")
    dart_reconcile.add_argument(
        "--strict", action="store_true", help="재무제표 receipt 누락 시 실패(exit 1)"
    )
    dart_reconcile.set_defaults(func=_cmd_dart_reconcile)

    dart_refetch_stale = dart_sub.add_parser(
        "refetch-stale",
        help="재무 payload 최신성 증명이 차단된 조합만 콕 집어 재수집",
    )
    dart_refetch_stale.add_argument("--year", required=True, help="bsns_year (예: 2025)")
    dart_refetch_stale.add_argument(
        "--max-calls", type=int, default=None, help="이번 실행의 총 API 호출 상한 (모든 키 합산)"
    )
    dart_refetch_stale.set_defaults(func=_cmd_dart_refetch_stale)

    dart_verify = dart_sub.add_parser(
        "verify",
        help="DART 원본 응답과 L1a 테이블의 무손실 보존 검증",
    )
    dart_verify.add_argument(
        "--skip",
        type=_dart_verify_skip,
        default=frozenset(),
        help="검증에서 제외할 그룹 (corp,company,financials; 쉼표 구분)",
    )
    dart_verify.set_defaults(func=_cmd_dart_verify)

    l1b = sub.add_parser("l1b", help="Layer 1b (파생 DB)")
    l1b_sub = l1b.add_subparsers(dest="l1b_command", required=True)

    l1b_build = l1b_sub.add_parser(
        "build", help="layer1a.db에서 layer1b.db 재적재 (API 호출 없음, 멱등)"
    )
    l1b_build.add_argument(
        "--only", default=None, help=f"콤마로 구분된 단계만 실행 ({','.join(_L1B_STEPS)})"
    )
    l1b_build.add_argument(
        "--full",
        action="store_true",
        help="전체 재빌드 (기본은 시계열 워터마크 증분)",
    )
    l1b_build.set_defaults(func=_cmd_l1b_build)

    l1b_sub.add_parser(
        "fiscal-calendar", help="L1a의 재무 셀에서 검증된 결산월 달력 구축 (API 호출 없음)"
    ).set_defaults(func=_cmd_l1b_fiscal_calendar)
    l1b_sub.add_parser(
        "identity-audit", help="L1a 공시 정체성 감사와 quarantine 원장 구축 (API 호출 없음)"
    ).set_defaults(func=_cmd_l1b_identity_audit)

    l2a = sub.add_parser("l2a", help="Layer 2a current indicator snapshot")
    l2a_sub = l2a.add_subparsers(dest="l2a_command", required=True)
    l2a_sub.add_parser(
        "run",
        help="read active layer1b.db and atomically reconcile layer2a.db",
    ).set_defaults(func=_cmd_l2a_run)
    l2a_sub.add_parser(
        "build-candidate",
        help="read layer1b.next.db and create layer2a.next.db once",
    ).set_defaults(func=_cmd_l2a_build_candidate)

    status = sub.add_parser("status", help="layer1a.db 현황")
    status.set_defaults(func=_cmd_status)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
