"""Layer 1 CLI.

    mystock-l1 krx fetch [--date D] [--from D] [--to D]   collect KRX days
    mystock-l1 krx reload                                 rebuild L1a from raw files
    mystock-l1 dart reload                                rebuild L1a from raw files
    mystock-l1 status                                     what is in layer1a.db

``krx fetch`` skips any (endpoint, params) already in ``fetch`` - a rerun over
a covered range costs zero API calls. ``reload`` never touches the network.

DART has no ``fetch`` subcommand yet: deciding when to call the API again
(watermark-driven via list.json, see docs/plan) is not implemented - only the
data structures it will read are in place (dart_filing.rcept_dt,
dart_financial_row's rcept_no lookup).
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from mystock.config import Settings
from mystock.db.ingestion.dart import raw as dart_raw
from mystock.db.ingestion.dart.client import (
    COMPANY_FIELDS,
    FINANCIAL_FIELDS,
    parse_corp_list_zip,
    parse_envelope,
    parse_flat_envelope,
)
from mystock.db.ingestion.dart.load import load_company, load_corp_list, load_financials
from mystock.db.ingestion.krx import raw as krx_raw
from mystock.db.ingestion.krx.client import (
    ENDPOINTS,
    MARKETS,
    KrxAuthError,
    KrxClient,
    KrxError,
    params_for,
)
from mystock.db.ingestion.krx.load import already_loaded, load_day, params_json
from mystock.db.storage.connection import open_layer1a

KST = ZoneInfo("Asia/Seoul")


def _iso_date(text: str) -> date:
    return datetime.strptime(text, "%Y-%m-%d").date()


def _cmd_krx_fetch(args: argparse.Namespace) -> int:
    settings = Settings()
    if settings.krx_api_key is None:
        print("KRX_API_KEY가 설정되지 않았습니다 (.env).", file=sys.stderr)
        return 2

    today = datetime.now(KST).date()
    end = min(args.to or args.date or today, today)
    start = args.since or args.date or end
    if start > end:
        print(f"날짜 범위 오류: {start} > {end}", file=sys.stderr)
        return 2

    conn = open_layer1a(settings.layer1a_db)
    done = already_loaded(conn)
    fetched = skipped = rows_written = 0
    try:
        with KrxClient(settings.krx_api_key.get_secret_value()) as client:
            day = end
            while day >= start:
                for market in MARKETS:
                    key = (ENDPOINTS[market], params_json(params_for(day)))
                    if key in done:
                        skipped += 1
                        continue
                    response = client.fetch_day(market, day)
                    path = krx_raw.raw_path(settings.krx_raw_dir, market, day)
                    krx_raw.write(path, response.body)
                    _, written = load_day(
                        conn,
                        market=market,
                        bas_dd=day,
                        endpoint=response.endpoint,
                        params=response.params,
                        rows=response.rows,
                        fetched_at=response.fetched_at,
                        http_status=response.http_status,
                        raw_file=path.relative_to(settings.data_root),
                    )
                    done.add(key)
                    fetched += 1
                    rows_written += written
                day -= timedelta(days=1)
    except KrxAuthError as exc:
        print(f"KRX 인증 실패: {exc}", file=sys.stderr)
        return 2
    except KrxError as exc:
        print(f"KRX 수집 실패: {exc}", file=sys.stderr)
        return 2
    finally:
        conn.close()

    print(f"krx: {fetched} fetched, {skipped} skipped, {rows_written:,} rows")
    return 0


def _cmd_krx_reload(_args: argparse.Namespace) -> int:
    settings = Settings()
    files = sorted(settings.krx_raw_dir.glob("*.json.gz"))
    conn = open_layer1a(settings.layer1a_db)
    total = 0
    try:
        for path in files:
            market, bas_dd = krx_raw.market_and_date(path)
            _, written = load_day(
                conn,
                market=market,  # type: ignore[arg-type]
                bas_dd=bas_dd,
                endpoint=ENDPOINTS[market],  # type: ignore[index]
                params=params_for(bas_dd),
                rows=krx_raw.read_rows(path),
                raw_file=path.relative_to(settings.data_root),
            )
            total += written
    finally:
        conn.close()
    print(f"reloaded {len(files)} files, {total:,} rows (no API calls)")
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
                as_of=date(2026, 7, 31),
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
    finally:
        conn.close()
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
        corp = conn.execute("SELECT COUNT(*) FROM dart_corp").fetchone()[0]
        company = conn.execute("SELECT COUNT(*) FROM dart_company").fetchone()[0]
        financial = conn.execute("SELECT COUNT(*) FROM dart_financial_row").fetchone()[0]
        filing = conn.execute("SELECT COUNT(*) FROM dart_filing").fetchone()[0]
    finally:
        conn.close()

    print(f"layer1a.db: {settings.layer1a_db}")
    print(f"  fetch          : {fetches:,} ({empty:,} with row_count=0)")
    print(f"  krx quotes     : {quotes:,}")
    if span[0]:
        print(f"  date range     : {span[0]} ~ {span[1]}  ({span[2]:,} days)")
        print(f"  issues         : {span[3]:,}")
    print(f"  dart corp      : {corp:,}")
    print(f"  dart company   : {company:,}")
    print(f"  dart financial : {financial:,}")
    print(f"  dart filing    : {filing:,} (list.json not fetched yet)")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mystock-l1", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    krx = sub.add_parser("krx", help="KRX OpenAPI 일별 시세")
    krx_sub = krx.add_subparsers(dest="krx_command", required=True)

    fetch = krx_sub.add_parser("fetch", help="API 수집 (이미 받은 날짜는 건너뜀)")
    fetch.add_argument("--date", type=_iso_date, help="하루만 (YYYY-MM-DD)")
    fetch.add_argument("--from", dest="since", type=_iso_date, help="시작일")
    fetch.add_argument("--to", type=_iso_date, help="종료일")
    fetch.set_defaults(func=_cmd_krx_fetch)

    reload_cmd = krx_sub.add_parser("reload", help="원본 파일에서 L1a 재적재 (API 호출 없음)")
    reload_cmd.set_defaults(func=_cmd_krx_reload)

    dart = sub.add_parser("dart", help="DART OpenAPI 기업목록·프로필·재무제표")
    dart_sub = dart.add_subparsers(dest="dart_command", required=True)
    dart_reload = dart_sub.add_parser(
        "reload", help="원본 파일에서 L1a 재적재 (corp/company/financials, API 호출 없음)"
    )
    dart_reload.set_defaults(func=_cmd_dart_reload)

    status = sub.add_parser("status", help="layer1a.db 현황")
    status.set_defaults(func=_cmd_status)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
