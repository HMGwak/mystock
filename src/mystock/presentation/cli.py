"""Command-line interface (plan todo 16).

Subcommands:

    ingest corplist                     corpCode.xml + company.json profiles
    ingest dart [--years Y0-Y1] [--corp CODE]
    ingest market [--date D] [--ohlcv-from Y] [--krx-from Y] [--krx-to D]
    update                              incremental: corplist refresh + filing
                                        discovery + new filings + today's market
    compute [--as-of TS]                full indicator recompute
    screen [--spec S] [--top N] [--export PATH.csv]
    status                              quota, coverage %, latest runs

Presentation rules (design-advisory §2): NO SQL and NO formulas here - every
handler composes service calls and prints human-readable tables with plain str
formatting (no rich/typer). Exit codes: 0 ok, 2 for usage/state errors
(argparse errors, unknown spec, screen before any l2_compute_run, ...).
QuotaExhausted on a bootstrap is a clean stop, not an error (exit 0).
"""

from __future__ import annotations

import argparse
import csv
import sqlite3
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from mystock.config import Settings
from mystock.indicators.models import SnapshotSpec
from mystock.indicators.service import latest_compute_run, recompute_indicators
from mystock.ingestion.dart import (
    DartClient,
    DartError,
    QuotaExhausted,
    RawFileStore,
    discover_filings,
    ingest_company_profiles,
    ingest_corplist,
)
from mystock.ingestion.krx_openapi import (
    MARKETS,
    KrxApiError,
    KrxAuthError,
    KrxOpenApiClient,
    ingested_fingerprints,
    krx_file_path,
    persist_krx_fetch,
    request_fingerprint,
)
from mystock.ingestion.market import (
    FdrClient,
    MarketSourceError,
    ohlcv_file_path,
    persist_fetch,
    snapshot_file_path,
)
from mystock.ingestion.normalize_krx import normalize_krx_bydd
from mystock.ingestion.normalize_market import normalize_ohlcv, normalize_snapshot
from mystock.ingestion.service import (
    BOOTSTRAP_REPRT_CODES,
    BOOTSTRAP_START_YEAR,
    bootstrap_dart,
    collection_status,
    ingest_dart_report,
    latest_ingestion_runs,
    listed_stock_codes,
)
from mystock.screening.scorecards import SCORECARDS
from mystock.screening.service import (
    ScreeningError,
    ScreenResultRow,
    latest_screen_run,
    load_screen_results,
    run_screen,
)
from mystock.storage.database import connect
from mystock.storage.migrations import migrate

KST = ZoneInfo("Asia/Seoul")
UPDATE_LOOKBACK_DAYS = 7  # filing discovery window for `update`

CSV_HEADER = ("rank", "stock_code", "corp_name", "score")


# ------------------------------------------------------------------ runtime


@dataclass
class _Runtime:
    settings: Settings
    conn: sqlite3.Connection


def _open_runtime() -> _Runtime:
    """Load settings, open the DB and apply pending migrations."""
    settings = Settings()
    conn = connect(settings.db_path)
    migrate(conn)
    return _Runtime(settings=settings, conn=conn)


# ------------------------------------------------------------------ arg types


def _year_range(text: str) -> tuple[int, int]:
    """Argparse type for --years Y0-Y1 (4-digit years, start <= end)."""
    parts = text.split("-")
    if len(parts) != 2 or not all(len(p) == 4 and p.isdigit() for p in parts):
        raise argparse.ArgumentTypeError(
            f"--years must be YYYY-YYYY (e.g. 2015-2024), got {text!r}"
        )
    start, end = int(parts[0]), int(parts[1])
    if start > end:
        raise argparse.ArgumentTypeError(f"--years start {start} is after end {end}")
    return (start, end)


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected an integer, got {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"value must be >= 1, got {value}")
    return value


def _as_of(text: str) -> datetime:
    """Argparse type for --as-of (ISO date/timestamp, interpreted as UTC)."""
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d", "%Y%m%d"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    raise argparse.ArgumentTypeError(
        f"--as-of must be YYYY-MM-DD[THH:MM:SS] or YYYYMMDD, got {text!r}"
    )


def _date_arg(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"--date must be YYYY-MM-DD, got {text!r}"
        ) from None


# ------------------------------------------------------------------ printing


def _print_kv(title: str, rows: Sequence[tuple[str, object]]) -> None:
    print(title)
    for key, value in rows:
        print(f"  {key:<26} {value}")


def _print_result_table(rows: Sequence[ScreenResultRow]) -> None:
    if not rows:
        print("  (통과 종목 없음)")
        return
    print(f"  {'rank':>4}  {'code':<6}  {'name':<24}  score")
    for row in rows:
        name = row.corp_name if len(row.corp_name) <= 24 else row.corp_name[:23] + "…"
        print(f"  {row.rank:>4}  {row.stock_code or '-':<6}  {name:<24}  {row.score_text}")


def _export_csv(path: Path, rows: Sequence[ScreenResultRow]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(CSV_HEADER)
        for row in rows:
            writer.writerow((row.rank, row.stock_code or "", row.corp_name, row.score_text))


# ------------------------------------------------------------------ handlers


def _cmd_ingest_corplist(_args: argparse.Namespace) -> int:
    rt = _open_runtime()
    with DartClient.from_settings(rt.settings) as client:
        store = RawFileStore(rt.conn, rt.settings.data_root)
        try:
            corplist = ingest_corplist(rt.conn, client, store, rt.settings)
            profiles = ingest_company_profiles(rt.conn, client, store, rt.settings)
        except QuotaExhausted as exc:
            print(f"일일 API 쿼터 소진: {exc} (내일 재실행하면 이어서 진행됩니다)")
            return 0
    _print_kv(
        "corplist:",
        (
            ("corporations upserted", corplist.corporations_upserted),
            ("securities upserted", corplist.securities_upserted),
            ("skipped malformed", corplist.skipped_malformed),
            ("from cache", corplist.from_cache),
        ),
    )
    _print_kv(
        "company profiles:",
        (
            ("targets", profiles.targets),
            ("profiles upserted", profiles.profiles_upserted),
            ("no_data", profiles.no_data),
            ("errors", profiles.errors),
            ("fetched / cached", f"{profiles.fetched} / {profiles.cached}"),
            ("quota exhausted", profiles.quota_exhausted),
        ),
    )
    return 0


def _cmd_ingest_dart(args: argparse.Namespace) -> int:
    rt = _open_runtime()
    start_year, end_year = args.years if args.years else (BOOTSTRAP_START_YEAR, None)
    with DartClient.from_settings(rt.settings) as client:
        store = RawFileStore(rt.conn, rt.settings.data_root)
        if args.corp:
            return _ingest_dart_single_corp(rt, client, store, args.corp, start_year, end_year)
        try:
            result = bootstrap_dart(
                rt.conn,
                client,
                store,
                rt.settings,
                start_year=start_year,
                end_year=end_year,
            )
        except QuotaExhausted as exc:
            print(f"일일 API 쿼터 소진: {exc} (내일 재실행하면 이어서 진행됩니다)")
            return 0
    _print_kv(
        "bootstrap summary:",
        (
            ("targets (corps)", result.targets),
            ("total slots", result.total_slots),
            ("already collected", result.already_collected),
            ("completed this run", result.completed),
            ("fetched / cached", f"{result.fetched} / {result.cached}"),
            ("failures", result.failures),
            ("remaining", result.remaining),
            ("quota exhausted", result.quota_exhausted),
            ("aborted", result.aborted),
        ),
    )
    return 0


def _ingest_dart_single_corp(
    rt: _Runtime,
    client: DartClient,
    store: RawFileStore,
    corp_code: str,
    start_year: int,
    end_year: int | None,
) -> int:
    final_end = end_year if end_year is not None else datetime.now(KST).date().year
    completed = failed = 0
    try:
        for year in range(start_year, final_end + 1):
            for reprt_code in BOOTSTRAP_REPRT_CODES:
                try:
                    result = ingest_dart_report(
                        rt.conn,
                        client,
                        store,
                        rt.settings,
                        corp_code=corp_code,
                        bsns_year=str(year),
                        reprt_code=reprt_code,
                    )
                except DartError as exc:
                    failed += 1
                    print(f"  ! {corp_code} {year}/{reprt_code}: {exc}", file=sys.stderr)
                    continue
                completed += 1
                print(
                    f"  {corp_code} {year}/{reprt_code}: {result.outcome}"
                    f" (scope={result.scope}, values={result.account_values},"
                    f" fetched={result.fetched}, cached={result.cached})"
                )
    except QuotaExhausted as exc:
        print(f"일일 API 쿼터 소진: {exc} (내일 재실행하면 이어서 진행됩니다)")
        return 0
    _print_kv(
        f"ingest dart {corp_code}:",
        (("completed slots", completed), ("failed slots", failed)),
    )
    return 0


def _month_windows(start: date, end: date) -> list[tuple[date, date]]:
    """[start, end] split into calendar-month windows."""
    windows: list[tuple[date, date]] = []
    cursor = start
    while cursor <= end:
        if cursor.month == 12:
            month_end = date(cursor.year, 12, 31)
        else:
            month_end = date(cursor.year, cursor.month + 1, 1) - timedelta(days=1)
        windows.append((cursor, min(month_end, end)))
        cursor = month_end + timedelta(days=1)
    return windows


def _ingest_market_snapshot(rt: _Runtime, client: FdrClient, day: date) -> str:
    fetch = client.fetch_snapshot(as_of=day)
    raw_id = persist_fetch(
        rt.conn,
        fetch,
        file_path=snapshot_file_path(rt.settings.l1_market_snapshots_dir, day),
        kind="snapshot",
        data_root=rt.settings.data_root,
    )
    result = normalize_snapshot(rt.conn, raw_id, day, fetch.records)
    return (
        f"{result.inserted_rows} rows (l1a_raw_file={int(raw_id)},"
        f" flags={len(result.flags)}, new_codes={len(result.new_security_codes)})"
    )


def _cmd_ingest_market_krx(rt: _Runtime, year_from: int, to_date: date | None) -> int:
    """KRX OpenAPI historical backfill: 2 calls/day (KOSPI+KOSDAQ), sequential.

    Resume-safe: a (market, day) is done when its request_fingerprint exists in
    l1a_raw_file (source='krx'); already-ingested days cost zero network calls.
    Non-trading days return 0 rows and are persisted (so resume skips them).
    Iteration is NEWEST-first (end -> start): fresh data lands first, and a
    previously-loaded prefix is simply skipped (0 calls) when reached.
    """
    key = rt.settings.krx_api_key
    if key is None:
        print("KRX_API_KEY가 설정되지 않았습니다 (.env).", file=sys.stderr)
        return 2
    start = date(year_from, 1, 1)
    end = min(to_date or datetime.now(KST).date(), datetime.now(KST).date())
    if start > end:
        print(f"백필 범위 오류: {start} > {end}", file=sys.stderr)
        return 2
    known = ingested_fingerprints(rt.conn)
    fetched = skipped = normalized_rows = 0
    try:
        with KrxOpenApiClient(key.get_secret_value()) as client:
            day = end
            day_index = 0
            total_days = (end - start).days + 1
            while day >= start:
                day_index += 1
                for market in MARKETS:
                    fingerprint = request_fingerprint(market, day)
                    if fingerprint in known:
                        skipped += 1
                        continue
                    fetch = client.fetch_bydd(market, day)
                    raw_id = persist_krx_fetch(
                        rt.conn,
                        fetch,
                        file_path=krx_file_path(
                            rt.settings.l1_market_krx_openapi_dir, market, day
                        ),
                        data_root=rt.settings.data_root,
                    )
                    known.add(fingerprint)
                    fetched += 1
                    if fetch.rows:
                        result = normalize_krx_bydd(rt.conn, raw_id, day, fetch.rows)
                        normalized_rows += result.inserted_rows + result.null_filled_rows
                if day_index % 50 == 0 or day == start:
                    print(
                        f"krx backfill {day.isoformat()} ({day_index}/{total_days} days):"
                        f" {fetched} fetched, {skipped} skipped, {normalized_rows} rows"
                    )
                day -= timedelta(days=1)
    except KrxAuthError as exc:
        print(f"KRX 인증 실패: {exc}", file=sys.stderr)
        return 2
    except KrxApiError as exc:
        print(f"KRX 수집 실패: {exc}", file=sys.stderr)
        return 2
    print(
        f"krx done: {fetched} fetched, {skipped} skipped (already ingested),"
        f" {normalized_rows} rows written"
    )
    return 0


def _cmd_ingest_market(args: argparse.Namespace) -> int:
    rt = _open_runtime()
    if args.krx_from is not None:
        return _cmd_ingest_market_krx(rt, args.krx_from, args.krx_to)
    day = args.date or datetime.now(KST).date()
    client = FdrClient()
    try:
        summary = _ingest_market_snapshot(rt, client, day)
    except MarketSourceError as exc:
        print(f"시세 스냅샷 수집 실패: {exc}", file=sys.stderr)
        return 2
    print(f"snapshot {day.isoformat()}: {summary}")

    if args.ohlcv_from is not None:
        codes = listed_stock_codes(rt.conn)
        windows = _month_windows(date(args.ohlcv_from, 1, 1), day)
        print(f"ohlcv backfill: {len(codes)} codes x {len(windows)} months")
        ok = failed = 0
        for code in codes:
            for window_start, window_end in windows:
                try:
                    fetch = client.fetch_ohlcv(code, window_start, window_end)
                    raw_id = persist_fetch(
                        rt.conn,
                        fetch,
                        file_path=ohlcv_file_path(
                            rt.settings.l1_market_ohlcv_dir, code, window_start
                        ),
                        kind="ohlcv",
                        data_root=rt.settings.data_root,
                    )
                    normalize_ohlcv(rt.conn, raw_id, code, fetch.records)
                except MarketSourceError as exc:
                    failed += 1
                    print(f"  ! ohlcv {code} {window_start}: {exc}", file=sys.stderr)
                    continue
                ok += 1
        print(f"ohlcv done: {ok} fetched, {failed} failed")
    return 0


def _cmd_update(_args: argparse.Namespace) -> int:
    rt = _open_runtime()
    today = datetime.now(KST).date()
    new_ingested = new_failed = 0
    discovered = 0
    with DartClient.from_settings(rt.settings) as client:
        store = RawFileStore(rt.conn, rt.settings.data_root)
        try:
            corplist = ingest_corplist(rt.conn, client, store, rt.settings, force=True)
            print(
                f"corplist refreshed: {corplist.corporations_upserted} corps,"
                f" {corplist.securities_upserted} securities"
            )
            discovery = discover_filings(
                rt.conn,
                client,
                store,
                rt.settings,
                start_date=today - timedelta(days=UPDATE_LOOKBACK_DAYS),
                end_date=today,
            )
            discovered = len(discovery.new_filings)
            print(
                f"filing discovery ({UPDATE_LOOKBACK_DAYS}d): {discovery.pages_fetched} pages,"
                f" {discovered} new/amended, {discovery.already_known} known"
            )
            for filing in discovery.new_filings:
                try:
                    ingest_dart_report(
                        rt.conn,
                        client,
                        store,
                        rt.settings,
                        corp_code=filing.corp_code,
                        bsns_year=filing.business_year,
                        reprt_code=filing.report_code,
                        revision_token=filing.revision_token,
                    )
                    new_ingested += 1
                except DartError as exc:
                    new_failed += 1
                    print(f"  ! {filing.corp_code} {filing.receipt_no}: {exc}", file=sys.stderr)
        except QuotaExhausted as exc:
            print(f"일일 API 쿼터 소진: {exc} (수집된 부분은 저장됐습니다)")
    try:
        summary = _ingest_market_snapshot(rt, FdrClient(), today)
        print(f"market snapshot {today.isoformat()}: {summary}")
    except MarketSourceError as exc:
        print(f"  ! 시세 스냅샷 수집 실패 (무시하고 계속): {exc}", file=sys.stderr)
    _print_kv(
        "update summary:",
        (
            ("new/amended filings", discovered),
            ("filings ingested", new_ingested),
            ("filing failures", new_failed),
        ),
    )
    if new_ingested > 0:
        snapshot = SnapshotSpec(
            available_as_of=datetime.now(UTC), ingested_through=datetime.now(UTC)
        )
        run_id = recompute_indicators(rt.conn, snapshot, layer="all")
        info = latest_compute_run(rt.conn, int(run_id))
        if info is None or info.status != "complete":
            print("  ! compute 실패 (다음 update 때 재시도)", file=sys.stderr)
            return 2
        print(
            f"정정/신규 반영 compute: run #{info.id} complete"
            f" (새 filing {new_ingested}건 반영)"
        )
    else:
        print("compute 생략 (새로 수집된 filing 없음)")
    return 0


def _cmd_compute(args: argparse.Namespace) -> int:
    rt = _open_runtime()
    as_of = args.as_of or datetime.now(UTC)
    snapshot = SnapshotSpec(available_as_of=as_of, ingested_through=datetime.now(UTC))
    run_id = recompute_indicators(rt.conn, snapshot, layer=args.layer)
    info = latest_compute_run(rt.conn, int(run_id))
    if info is None or info.status != "complete":
        detail = info.detail_json if info else "no run row"
        print(f"l2_compute_run {int(run_id)} 실패: {detail}", file=sys.stderr)
        return 2
    _print_kv(
        f"l2_compute_run {info.id}:",
        (
            ("status", info.status),
            ("layer", args.layer),
            ("available_as_of", info.available_as_of),
            ("input fingerprint", f"{info.input_fingerprint[:16]}…"),
            ("finished at", info.finished_at),
        ),
    )
    return 0


def _cmd_screen(args: argparse.Namespace) -> int:
    spec = SCORECARDS.get(args.spec)
    if spec is None:
        print(
            f"알 수 없는 스펙 {args.spec!r} (사용 가능: {', '.join(sorted(SCORECARDS))})",
            file=sys.stderr,
        )
        return 2
    rt = _open_runtime()
    try:
        screen_run_id = run_screen(rt.conn, spec)
    except ScreeningError as exc:
        if "no complete l2_compute_run" in str(exc):
            print("l2_compute_run 없음: 먼저 `mystock compute`를 실행하세요.", file=sys.stderr)
        else:
            print(f"screen 실패: {exc}", file=sys.stderr)
        return 2
    rows = load_screen_results(rt.conn, screen_run_id, top=args.top)
    print(f"l2_screen_run {screen_run_id} (spec={spec.name}, top {args.top})")
    _print_result_table(rows)
    if args.export:
        _export_csv(Path(args.export), rows)
        print(f"exported {len(rows)} rows -> {args.export}")
    return 0


def _cmd_status(_args: argparse.Namespace) -> int:
    rt = _open_runtime()
    status = collection_status(rt.conn, rt.settings)
    _print_kv(
        "quota (DART):",
        (
            ("remaining today", f"{status.dart_quota_remaining} / {status.dart_daily_budget}"),
        ),
    )
    _print_kv(
        "collection coverage:",
        (
            ("bootstrap universe", f"{status.targets} corps"),
            (
                "slots collected",
                f"{status.collected_slots} / {status.total_slots}"
                f" ({status.coverage_pct:.1f}%)",
            ),
        ),
    )
    print("latest ingestion runs:")
    runs = latest_ingestion_runs(rt.conn, limit=5)
    if not runs:
        print("  (없음)")
    for run in runs:
        print(
            f"  #{run['id']:<5} {run['source']:<7} {run['kind']:<12} {run['outcome']}"
        )
    compute = latest_compute_run(rt.conn)
    screen = latest_screen_run(rt.conn)
    _print_kv(
        "latest runs:",
        (
            (
                "l2_compute_run",
                f"#{compute.id} {compute.status} (as_of {compute.available_as_of})"
                if compute
                else "(없음)",
            ),
            (
                "l2_screen_run",
                f"#{screen.id} spec={screen.spec_name} (l2_compute_run #{screen.compute_run_id})"
                if screen
                else "(없음)",
            ),
        ),
    )
    return 0


# ------------------------------------------------------------------ parser


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser with every subcommand wired to its handler."""
    parser = argparse.ArgumentParser(
        prog="mystock",
        description="Local stock screener: DART financials + market data.",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    ingest = sub.add_parser("ingest", help="수집 (corplist / dart 재무 / 시세)")
    ingest_sub = ingest.add_subparsers(dest="ingest_command", required=True, metavar="WHAT")

    p_corplist = ingest_sub.add_parser(
        "corplist", help="corpCode.xml + 상장사 프로필(company.json) 수집"
    )
    p_corplist.set_defaults(handler=_cmd_ingest_corplist)

    p_dart = ingest_sub.add_parser(
        "dart", help="재무제표 수집 (기본: 전 상장사 부트스트랩, 재개 가능)"
    )
    p_dart.add_argument(
        "--years",
        type=_year_range,
        metavar="Y0-Y1",
        help=f"사업연도 범위 (기본: {BOOTSTRAP_START_YEAR}-올해)",
    )
    p_dart.add_argument("--corp", metavar="CODE", help="단일 corp_code만 수집")
    p_dart.set_defaults(handler=_cmd_ingest_dart)

    p_market = ingest_sub.add_parser("market", help="시세 수집 (KRX-MARCAP 스냅샷 + OHLCV)")
    p_market.add_argument("--date", type=_date_arg, metavar="D", help="스냅샷 기준일 (기본: 오늘)")
    p_market.add_argument(
        "--ohlcv-from",
        type=int,
        metavar="Y",
        help="해당 연도 1월부터 전 종목 OHLCV 백필",
    )
    p_market.add_argument(
        "--krx-from",
        type=int,
        metavar="Y",
        help="해당 연도 1월 1일부터 KRX OpenAPI 일별 시세 백필 (시장당 1콜/일)",
    )
    p_market.add_argument(
        "--krx-to",
        type=_date_arg,
        metavar="D",
        help="KRX OpenAPI 백필 종료일 (기본: 오늘)",
    )
    p_market.set_defaults(handler=_cmd_ingest_market)

    p_update = sub.add_parser(
        "update",
        help="증분 수집: corplist 갱신 + 공시 discovery + 신규/정정분 수집 + 오늘 시세",
    )
    p_update.set_defaults(handler=_cmd_update)

    p_compute = sub.add_parser("compute", help="지표 전체 재계산 (l2_compute_run 발행)")
    p_compute.add_argument(
        "--as-of",
        type=_as_of,
        metavar="TS",
        help="스냅샷 기준 시각 (기본: 지금; 이후 접수분 제외)",
    )
    p_compute.add_argument(
        "--layer",
        choices=("all", "statements", "market"),
        default="all",
        help="발행할 지표 레이어: statements=L2a(재무제표 유래만, security-subject 0건),"
        " market=L2b(price_to_* 만), all=전체 (기본)",
    )
    p_compute.set_defaults(handler=_cmd_compute)

    p_screen = sub.add_parser("screen", help="최신 compute_run에 스코어카드 적용")
    p_screen.add_argument("--spec", default="default_balanced", help="스코어카드 이름")
    p_screen.add_argument("--top", type=_positive_int, default=20, metavar="N")
    p_screen.add_argument("--export", metavar="PATH.csv", help="결과를 CSV로 저장")
    p_screen.set_defaults(handler=_cmd_screen)

    p_status = sub.add_parser("status", help="쿼터 잔량, 수집 커버리지, 최신 run 요약")
    p_status.set_defaults(handler=_cmd_status)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Shared entry point for `mystock`, `python -m mystock`, and `python main.py`."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except ValidationError:
        print(
            "설정 오류: DART_API_KEY 등 환경 설정을 확인하세요 (.env).",
            file=sys.stderr,
        )
        return 2
