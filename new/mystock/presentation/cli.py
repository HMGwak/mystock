"""Layer 1 CLI.

    mystock-l1 krx fetch [--date D] [--from D] [--to D]   collect KRX days
    mystock-l1 krx reload                                 rebuild L1a from raw files
    mystock-l1 status                                     what is in layer1a.db

``fetch`` skips any (endpoint, params) already in ``fetch`` - a rerun over a
covered range costs zero API calls. ``reload`` never touches the network.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from mystock.config import Settings
from mystock.db.ingestion.krx import raw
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
                    path = raw.raw_path(settings.krx_raw_dir, market, day)
                    raw.write(path, response.body)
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
            market, bas_dd = raw.market_and_date(path)
            _, written = load_day(
                conn,
                market=market,  # type: ignore[arg-type]
                bas_dd=bas_dd,
                endpoint=ENDPOINTS[market],  # type: ignore[index]
                params=params_for(bas_dd),
                rows=raw.read_rows(path),
                raw_file=path.relative_to(settings.data_root),
            )
            total += written
    finally:
        conn.close()
    print(f"reloaded {len(files)} files, {total:,} rows (no API calls)")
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
    finally:
        conn.close()

    print(f"layer1a.db: {settings.layer1a_db}")
    print(f"  fetch        : {fetches:,} ({empty:,} empty / non-trading)")
    print(f"  krx quotes   : {quotes:,}")
    if span[0]:
        print(f"  date range   : {span[0]} ~ {span[1]}  ({span[2]:,} days)")
        print(f"  issues       : {span[3]:,}")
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

    status = sub.add_parser("status", help="layer1a.db 현황")
    status.set_defaults(func=_cmd_status)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
