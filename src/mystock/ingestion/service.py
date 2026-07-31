"""Ingestion orchestration: fnlttSinglAcntAll with CFS->OFS fallback (plan todo 5).

Processing order per report (design-advisory §6):
cache check (request_fingerprint + revision_token) -> budget reserve -> fetch
-> commit raw -> inspect vendor status -> normalize from stored bytes -> commit
the batch plus its l1a_normalization_run in ONE transaction.

Scope policy: fs_div=CFS first; on vendor status 013 the CFS raw is kept as a
cached no_data and OFS is fetched. Scope is NEVER mixed inside one report -
every l1b_account_value of a batch carries the single chosen scope, and
filing.statement_scope records it (l1b_report_period inherits scope via filing).
CFS 013 + OFS 013 = outcome 'no_data' (one l1a_normalization_run per raw), never
an exception.

Idempotency: exactly one l1a_normalization_run keyed by
(raw_file_id, normalizer_version) is written per attempt; a cached raw that
already has one is replayed from its recorded detail without inserting
duplicate rows. The raw file is never deleted on normalize failure, and
refetches (new revision_token from an amendment, or force=True) land in new
files - originals are never overwritten.

Bootstrap (plan todo 7): bootstrap_dart backfills the whole listed (Y/K)
universe x bsns_year 2015..current (inclusive) x all four reprt_codes by
calling ingest_dart_report per slot - fnlttSinglAcntAll directly, list.json
is never called (it is update-only). Progress is reconstructed from
l1a_ingestion_run + l1a_raw_file (no separate state file), so a restart resumes from
the uncollected slots; QuotaExhausted stops the loop cleanly with progress
and ETA reported, and individual failures are recorded as failed runs while
the loop continues (aborting after a run of consecutive failures).
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from mystock.config import Settings
from mystock.domain.identifiers import StatementScope
from mystock.ingestion.dart import (
    FATAL_VENDOR_STATUSES,
    VENDOR_STATUS_NO_DATA,
    VENDOR_STATUS_OK,
    CallBudget,
    DartClient,
    DartError,
    FetchedPayload,
    QuotaExhausted,
    RawFileStore,
    StoredRawFile,
    VendorStatusError,
    _begin_run,
    _finish_run,
    _kst_today,
    _record_normalization,
    _utcnow,
    request_fingerprint,
)
from mystock.ingestion.normalize_dart import (
    NORMALIZER_FINANCIALS,
    REPORT_CODES,
    FinancialNormalizeError,
    NormalizedReport,
    normalize_fnltt_singl_acnt_all,
)

logger = logging.getLogger(__name__)

FINANCIALS_ENDPOINT = "fnlttSinglAcntAll.json"


class UnknownCorporationError(DartError):
    """ingest_dart_report called for a corp_code with no corporation row."""


@dataclass(frozen=True)
class ReportIngestResult:
    """Outcome of one ingest_dart_report call (one corp/year/report slot)."""

    corp_code: str
    bsns_year: str
    reprt_code: str
    outcome: str  # data | no_data
    scope: StatementScope | None  # chosen scope; None when outcome == 'no_data'
    filing_id: int | None
    raw_file_ids: tuple[int, ...]  # every raw touched (CFS + OFS on fallback)
    fetched: int  # network calls made
    cached: int  # cache hits used
    report_periods: int
    account_values: int
    errors: tuple[str, ...]  # collected row-level errors (see normalize_dart)

    @property
    def from_cache(self) -> bool:
        """True when the whole request was served from preserved raws."""
        return self.fetched == 0


def ingest_dart_report(
    conn: sqlite3.Connection,
    client: DartClient,
    store: RawFileStore,
    settings: Settings,
    *,
    corp_code: str,
    bsns_year: str,
    reprt_code: str,
    revision_token: str | None = None,
    force: bool = False,
    today: date | None = None,
) -> ReportIngestResult:
    """Ingest one (corp, bsns_year, reprt_code) financial statement, CFS first.

    ``revision_token`` (the newest rcept_no discovered via list.json - see
    dart.latest_filing_revision_token) restricts the cache to a raw stored
    with that exact token: a newly discovered amendment bypasses stale raws.
    QuotaExhausted/VendorStatusError/... mark the l1a_ingestion_run and propagate;
    the caller (bootstrap loop, todo 7) decides how to continue.
    """
    _validate_request(corp_code, bsns_year, reprt_code)
    row = conn.execute(
        "SELECT id FROM l1b_corporation WHERE corp_code = ?", (corp_code,)
    ).fetchone()
    if row is None:
        raise UnknownCorporationError(
            f"unknown corp_code {corp_code!r}: run corplist ingestion first"
        )
    corporation_id = row[0]

    run_id = _begin_run(conn, "dart", "financials")
    budget = CallBudget(
        conn,
        source="dart",
        daily_budget=settings.daily_api_budget,
        today=(lambda: today) if today is not None else None,
    )
    context = {"corp_code": corp_code, "bsns_year": bsns_year, "reprt_code": reprt_code}
    try:
        result = _ingest_report(
            conn,
            client,
            store,
            budget,
            settings,
            run_id=run_id,
            corporation_id=corporation_id,
            corp_code=corp_code,
            bsns_year=bsns_year,
            reprt_code=reprt_code,
            revision_token=revision_token,
            force=force,
        )
    except QuotaExhausted as exc:
        _finish_run(conn, run_id, "quota_exhausted", {**context, "error": str(exc)})
        raise
    except DartError as exc:
        _finish_run(conn, run_id, "failed", {**context, "error": str(exc)})
        raise
    except Exception as exc:  # unexpected: the run still gets a terminal state
        _finish_run(conn, run_id, "failed", {**context, "error": f"unexpected: {exc!r}"})
        raise
    _finish_run(
        conn,
        run_id,
        "complete",
        {
            **context,
            "outcome": result.outcome,
            "scope": result.scope,
            "filing_id": result.filing_id,
            "fetched": result.fetched,
            "cached": result.cached,
            "report_periods": result.report_periods,
            "account_values": result.account_values,
            "collected_errors": len(result.errors),
        },
    )
    return result


def _validate_request(corp_code: str, bsns_year: str, reprt_code: str) -> None:
    if not corp_code or not corp_code.strip():
        raise ValueError("corp_code must be a non-empty string")
    if not (len(bsns_year) == 4 and bsns_year.isdigit()):
        raise ValueError(f"bsns_year must be a 4-digit year label, got {bsns_year!r}")
    if reprt_code not in REPORT_CODES:
        raise ValueError(f"reprt_code must be one of {sorted(REPORT_CODES)}, got {reprt_code!r}")


def _ingest_report(
    conn: sqlite3.Connection,
    client: DartClient,
    store: RawFileStore,
    budget: CallBudget,
    settings: Settings,
    *,
    run_id: int,
    corporation_id: int,
    corp_code: str,
    bsns_year: str,
    reprt_code: str,
    revision_token: str | None,
    force: bool,
) -> ReportIngestResult:
    raw_ids: list[int] = []
    fetched = cached = 0

    cfs_raw, cfs_cached = _obtain_scope_raw(
        conn,
        client,
        store,
        budget,
        settings,
        run_id=run_id,
        corp_code=corp_code,
        bsns_year=bsns_year,
        reprt_code=reprt_code,
        scope="CFS",
        revision_token=revision_token,
        force=force,
    )
    raw_ids.append(int(cfs_raw.id))
    fetched += 0 if cfs_cached else 1
    cached += 1 if cfs_cached else 0

    if cfs_raw.vendor_status == VENDOR_STATUS_NO_DATA:
        # Expected absence of consolidated statements: keep the 013 raw as a
        # cached no_data and retry once with separate (OFS) statements.
        _record_normalization(
            conn,
            cfs_raw.id,
            NORMALIZER_FINANCIALS,
            "no_data",
            {"scope": "CFS", "reason": "vendor_013", "fallback": "OFS"},
        )
        ofs_raw, ofs_cached = _obtain_scope_raw(
            conn,
            client,
            store,
            budget,
            settings,
            run_id=run_id,
            corp_code=corp_code,
            bsns_year=bsns_year,
            reprt_code=reprt_code,
            scope="OFS",
            revision_token=revision_token,
            force=force,
        )
        raw_ids.append(int(ofs_raw.id))
        fetched += 0 if ofs_cached else 1
        cached += 1 if ofs_cached else 0
        if ofs_raw.vendor_status == VENDOR_STATUS_NO_DATA:
            # CFS 013 + OFS 013 is a legitimate no_data, not an error.
            _record_normalization(
                conn,
                ofs_raw.id,
                NORMALIZER_FINANCIALS,
                "no_data",
                {"scope": "OFS", "reason": "vendor_013"},
            )
            return ReportIngestResult(
                corp_code=corp_code,
                bsns_year=bsns_year,
                reprt_code=reprt_code,
                outcome="no_data",
                scope=None,
                filing_id=None,
                raw_file_ids=tuple(raw_ids),
                fetched=fetched,
                cached=cached,
                report_periods=0,
                account_values=0,
                errors=(),
            )
        chosen, scope = ofs_raw, "OFS"
    else:
        chosen, scope = cfs_raw, "CFS"

    existing = conn.execute(
        "SELECT id, outcome, detail_json FROM l1a_normalization_run"
        " WHERE raw_file_id = ? AND normalizer_version = ?",
        (int(chosen.id), NORMALIZER_FINANCIALS),
    ).fetchone()
    if existing is not None:
        # Already normalized with this version: replay the recorded outcome,
        # never insert duplicate rows.
        return _replay(
            existing,
            corp_code=corp_code,
            bsns_year=bsns_year,
            reprt_code=reprt_code,
            raw_ids=tuple(raw_ids),
            fetched=fetched,
            cached=cached,
        )

    try:
        body = store.load_bytes(chosen)
        normalized = normalize_fnltt_singl_acnt_all(body, expected_corp_code=corp_code)
    except Exception as exc:
        # Every attempted normalization gets a terminal row, including an
        # unexpected parser defect. The preserved raw remains available for a
        # corrected normalizer version.
        _record_normalization(
            conn,
            chosen.id,
            NORMALIZER_FINANCIALS,
            "error",
            {"scope": scope, "error": str(exc)},
        )
        raise

    if normalized is None or not normalized.values:
        collected_errors = () if normalized is None else normalized.errors
        _record_normalization(
            conn,
            chosen.id,
            NORMALIZER_FINANCIALS,
            "no_data",
            {
                "scope": scope,
                "reason": "empty_statement_list",
                "errors": list(collected_errors),
            },
        )
        return ReportIngestResult(
            corp_code=corp_code,
            bsns_year=bsns_year,
            reprt_code=reprt_code,
            outcome="no_data",
            scope=None,
            filing_id=None,
            raw_file_ids=tuple(raw_ids),
            fetched=fetched,
            cached=cached,
            report_periods=0,
            account_values=0,
            errors=collected_errors,
        )

    try:
        filing_id, period_count = _commit_batch(
            conn,
            corporation_id=corporation_id,
            scope=scope,
            normalized=normalized,
            raw_file_id=chosen.id,
        )
    except Exception as exc:
        # _commit_batch rolls the fact batch and its data outcome back as one
        # transaction. Record the failed attempt separately after rollback.
        _record_normalization(
            conn,
            chosen.id,
            NORMALIZER_FINANCIALS,
            "error",
            {"scope": scope, "error": f"batch_commit: {exc}"},
        )
        raise
    return ReportIngestResult(
        corp_code=corp_code,
        bsns_year=bsns_year,
        reprt_code=reprt_code,
        outcome="data",
        scope=scope,
        filing_id=filing_id,
        raw_file_ids=tuple(raw_ids),
        fetched=fetched,
        cached=cached,
        report_periods=period_count,
        account_values=len(normalized.values),
        errors=normalized.errors,
    )


def _obtain_scope_raw(
    conn: sqlite3.Connection,
    client: DartClient,
    store: RawFileStore,
    budget: CallBudget,
    settings: Settings,
    *,
    run_id: int,
    corp_code: str,
    bsns_year: str,
    reprt_code: str,
    scope: StatementScope,
    revision_token: str | None,
    force: bool,
) -> tuple[StoredRawFile, bool]:
    """Return (raw, from_cache) for one scope; reserves budget BEFORE fetching."""
    params = {
        "corp_code": corp_code,
        "bsns_year": bsns_year,
        "reprt_code": reprt_code,
        "fs_div": scope,
    }
    fingerprint = request_fingerprint(params)
    cached_raw = (
        None
        if force
        else store.find(
            "dart", FINANCIALS_ENDPOINT, fingerprint, revision_token=revision_token
        )
    )
    if cached_raw is not None:
        return cached_raw, True
    budget.reserve(1)  # raises QuotaExhausted BEFORE any network call
    payload = client.fetch_json(FINANCIALS_ENDPOINT, params)
    receipt_no = _peek_receipt_no(payload)
    directory = settings.l1_dart_financials_dir / corp_code / bsns_year
    filename = (
        f"{reprt_code}_{scope}.json.gz"
        if receipt_no is None
        else f"{reprt_code}_{scope}_{receipt_no}.json.gz"
    )
    stored = store.save(
        ingestion_run_id=run_id,
        source="dart",
        endpoint=FINANCIALS_ENDPOINT,
        params=params,
        payload=payload,
        directory=directory,
        filename=_unclobbered(directory, filename),
        codec="gzip",
        # The discovery token is the cache-generation key. In particular, a
        # 013 envelope has no rcept_no of its own but must still be cacheable
        # for that discovered revision. Bootstrap calls without a discovery
        # token use the receipt embedded in a successful response.
        revision_token=revision_token if revision_token is not None else receipt_no,
    )
    return stored, False


def _peek_receipt_no(payload: FetchedPayload) -> str | None:
    """Best-effort rcept_no extraction for the raw's revision_token (None on 013).

    Structural problems are NOT reported here - the bytes are preserved and
    normalization is the strict gate.
    """
    if payload.vendor_status != VENDOR_STATUS_OK:
        return None
    try:
        data = json.loads(payload.body.decode("utf-8"))
        receipt = data["list"][0]["rcept_no"]
    except (UnicodeDecodeError, json.JSONDecodeError, KeyError, IndexError, TypeError):
        return None
    if isinstance(receipt, str) and receipt.strip():
        return receipt.strip()
    return None


def _unclobbered(directory: Path, filename: str) -> str:
    """Pick a free filename instead of overwriting an existing raw file.

    raw payloads are immutable originals (L1a): an amendment refetch or a
    forced refresh must never replace bytes an older l1a_raw_file row points to.
    """
    if not (directory / filename).exists():
        return filename
    stem = filename[: -len(".json.gz")]
    counter = 2
    while (directory / f"{stem}_{counter}.json.gz").exists():
        counter += 1
    return f"{stem}_{counter}.json.gz"


def _replay(
    existing: tuple[int, str, str | None],
    *,
    corp_code: str,
    bsns_year: str,
    reprt_code: str,
    raw_ids: tuple[int, ...],
    fetched: int,
    cached: int,
) -> ReportIngestResult:
    """Rebuild the result from a previously recorded l1a_normalization_run."""
    _run_id, outcome, detail_json = existing
    detail = json.loads(detail_json) if detail_json else {}
    if outcome == "error":
        # Same bytes + same normalizer version = the same failure; surface it
        # again instead of silently skipping.
        raise FinancialNormalizeError(
            f"l1a_raw_file already failed normalization with {NORMALIZER_FINANCIALS}: "
            f"{detail.get('error', 'no detail')}"
        )
    scope = detail.get("scope")
    return ReportIngestResult(
        corp_code=corp_code,
        bsns_year=bsns_year,
        reprt_code=reprt_code,
        outcome=outcome,
        scope=scope if outcome == "data" else None,
        filing_id=detail.get("filing_id"),
        raw_file_ids=raw_ids,
        fetched=fetched,
        cached=cached,
        report_periods=detail.get("report_periods", 0),
        account_values=detail.get("account_values", 0),
        errors=tuple(detail.get("errors", ())),
    )


def _accepted_at_from_receipt(receipt_no: str) -> str | None:
    """Derive a filing's acceptance date from its DART receipt number.

    The fnlttSinglAcntAll payload carries only ``rcept_no`` (verified against
    tests/fixtures/raw/*.json) - it has no ``rcept_dt`` field. DART receipt
    numbers are date-prefixed (``YYYYMMDD`` + sequence), so the acceptance
    date is recoverable from the first 8 digits. This is the same value the
    discovery path stores from list.json's ``rcept_dt`` column
    (ingestion/dart.py). Returns None when the prefix is not a plausible
    date: unparseable provenance stays NULL rather than fabricated.
    """
    prefix = receipt_no.strip()[:8]
    if len(prefix) != 8 or not prefix.isdigit():
        return None
    try:
        date(int(prefix[:4]), int(prefix[4:6]), int(prefix[6:8]))
    except ValueError:
        return None
    return prefix


def _commit_batch(
    conn: sqlite3.Connection,
    *,
    corporation_id: int,
    scope: StatementScope,
    normalized: NormalizedReport,
    raw_file_id: int,
) -> tuple[int, int]:
    """Insert filing + report_periods + account_values + l1a_normalization_run atomically.

    One transaction: a crash leaves either the whole batch (with its run row)
    or nothing, so a later cache hit can never see data without its
    l1a_normalization_run and duplicate it.
    """
    now = _utcnow()
    with conn:
        conn.execute(
            "INSERT INTO l1b_filing ("
            " corporation_id, receipt_no, business_year, report_code, statement_scope,"
            " accepted_at, created_at"
            " ) VALUES (?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(receipt_no) DO UPDATE SET"
            " statement_scope = excluded.statement_scope,"
            " accepted_at = COALESCE(l1b_filing.accepted_at, excluded.accepted_at)",
            (
                corporation_id,
                normalized.receipt_no,
                normalized.business_year,
                normalized.report_code,
                scope,
                _accepted_at_from_receipt(normalized.receipt_no),
                now,
            ),
        )
        filing_id = conn.execute(
            "SELECT id FROM l1b_filing WHERE receipt_no = ?", (normalized.receipt_no,)
        ).fetchone()[0]
        period_ids: dict[tuple[str, str], int] = {}
        for period in normalized.periods:
            cursor = conn.execute(
                "INSERT INTO l1b_report_period ("
                " filing_id, statement_kind, source_column, period_role, value_semantics,"
                " period_start, period_end, duration_days"
                " ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    filing_id,
                    period.statement_kind,
                    period.source_column,
                    period.period_role,
                    period.value_semantics,
                    period.period_start,
                    period.period_end,
                    period.duration_days,
                ),
            )
            period_ids[(period.statement_kind, period.source_column)] = cursor.lastrowid or 0
        for value in normalized.values:
            conn.execute(
                "INSERT INTO l1b_account_value ("
                " report_period_id, row_ordinal, statement_scope, source_account_id,"
                " account_name, account_detail, source_value_text, amount_text,"
                " currency, unit_multiplier"
                " ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    period_ids[(value.statement_kind, value.source_column)],
                    value.row_ordinal,
                    scope,
                    value.source_account_id,
                    value.account_name,
                    value.account_detail,
                    value.source_value_text,
                    value.amount_text,
                    value.currency,
                    value.unit_multiplier,
                ),
            )
        detail = {
            "filing_id": filing_id,
            "scope": scope,
            "report_periods": len(period_ids),
            "account_values": len(normalized.values),
            "errors": list(normalized.errors),
        }
        conn.execute(
            "INSERT INTO l1a_normalization_run ("
            " raw_file_id, normalizer_version, outcome, detail_json, started_at, finished_at"
            " ) VALUES (?, ?, 'data', ?, ?, ?)",
            (
                int(raw_file_id),
                NORMALIZER_FINANCIALS,
                json.dumps(detail, ensure_ascii=False, sort_keys=True),
                now,
                now,
            ),
        )
    return filing_id, len(period_ids)


# ----------------------------------------------------------- bootstrap (todo 7)
#
# Bulk backfill: every listed (Y/K) corporation x bsns_year 2015..current
# (inclusive) x all four reprt_codes, requested directly from
# fnlttSinglAcntAll (rcept_no is NOT needed; list.json is update-only and is
# never called here). Sequential only - no parallelism, no fnlttMultiAcnt.
# Call estimate: ~2,600 corps x 11 years x 4 reports ~= 114k + OFS fallback
# calls, spread over days at the 19,500/day budget.

BOOTSTRAP_START_YEAR = 2015
# Request order within one (corp, year): 1Q / half-year / 3Q / annual.
BOOTSTRAP_REPRT_CODES: tuple[str, ...] = ("11013", "11012", "11014", "11011")
BOOTSTRAP_CORP_CLASSES: tuple[str, ...] = ("Y", "K")  # KOSPI / KOSDAQ
MAX_CONSECUTIVE_FAILURES = 10
_PROGRESS_EVERY = 25


@dataclass(frozen=True)
class BootstrapResult:
    """Aggregate outcome of one bootstrap_dart run."""

    run_id: int
    targets: int  # corporations in the bootstrap universe
    years: tuple[int, ...]
    reprt_codes: tuple[str, ...]
    total_slots: int  # targets x years x reprt_codes
    already_collected: int  # slots skipped as already collected at run start
    completed: int  # slots newly collected this run (data or no_data)
    fetched: int  # network calls made this run
    cached: int  # cache hits used this run (e.g. CFS replay before an OFS leg)
    failures: int  # individual slot failures this run (recorded as failed runs)
    remaining: int  # slots still uncollected at return (failed + not attempted)
    quota_exhausted: bool
    aborted: bool  # stopped early: fatal vendor status or consecutive failures
    failure_samples: tuple[str, ...]  # first few failure descriptions


def bootstrap_dart(
    conn: sqlite3.Connection,
    client: DartClient,
    store: RawFileStore,
    settings: Settings,
    *,
    start_year: int = BOOTSTRAP_START_YEAR,
    end_year: int | None = None,
    reprt_codes: Sequence[str] = BOOTSTRAP_REPRT_CODES,
    max_consecutive_failures: int = MAX_CONSECUTIVE_FAILURES,
    today: date | None = None,
    progress: Callable[[str], None] | None = print,
) -> BootstrapResult:
    """Backfill fnlttSinglAcntAll for the whole listed universe, resumably.

    Targets: corporations that have a security (stock_code) AND a
    l1b_corporation_profile with corp_class in (Y, K). The cartesian product
    targets x years x reprt_codes is iterated newest-year-first (year DESC,
    then corp, then reprt), each slot via :func:`ingest_dart_report` (CFS
    first, OFS fallback on 013); list.json is never called.

    Resume model: NO separate state file. A slot counts as collected iff
    l1a_raw_file already holds its CFS raw with vendor status 000, or any OFS raw
    (an OFS raw exists only after the 013 fallback ran to completion); a slot
    interrupted between the 013 CFS raw and the OFS fetch is retried with the
    CFS leg served from cache - never a duplicate network call.

    QuotaExhausted stops the loop cleanly (result.quota_exhausted=True - the
    CLI maps that to exit 0) with progress/ETA reported on the ``progress``
    sink; a rerun on the next KST day resumes from the uncollected slots.
    Individual failures are recorded as failed ingestion_runs and the loop
    continues; ``max_consecutive_failures`` in a row (or a fatal vendor
    status) aborts the run. Unexpected exceptions mark the run failed and
    propagate.
    """
    effective_today = today or _kst_today()
    final_end_year = end_year if end_year is not None else effective_today.year
    if start_year > final_end_year:
        raise ValueError(f"start_year {start_year} is after end_year {final_end_year}")
    codes = tuple(dict.fromkeys(reprt_codes))
    if not codes:
        raise ValueError("reprt_codes must not be empty")
    unknown_codes = [code for code in codes if code not in REPORT_CODES]
    if unknown_codes:
        raise ValueError(f"unknown reprt_code(s) {unknown_codes}: expected {sorted(REPORT_CODES)}")
    if max_consecutive_failures < 1:
        raise ValueError("max_consecutive_failures must be >= 1")

    years = tuple(range(start_year, final_end_year + 1))
    targets = _bootstrap_targets(conn)
    total_slots = len(targets) * len(years) * len(codes)
    pending = _uncollected_slots(conn, targets, years, codes)
    already_collected = total_slots - len(pending)

    def emit(message: str) -> None:
        if progress is not None:
            progress(message)

    emit(
        f"bootstrap start: {len(targets)} corps (listed Y/K) x {years[0]}..{years[-1]} "
        f"x {len(codes)} reports = {total_slots} slots; "
        f"{already_collected} already collected, {len(pending)} pending"
    )

    run_id = _begin_run(conn, "dart", "bootstrap")
    completed = fetched = cached = failures = consecutive_failures = 0
    quota_exhausted = aborted = False
    abort_reason: str | None = None
    failure_samples: list[str] = []

    def detail() -> dict[str, object]:
        return {
            "targets": len(targets),
            "start_year": years[0],
            "end_year": years[-1],
            "reprt_codes": list(codes),
            "total_slots": total_slots,
            "already_collected": already_collected,
            "completed": completed,
            "fetched": fetched,
            "cached": cached,
            "failures": failures,
            "remaining": len(pending) - completed,
            "quota_exhausted": quota_exhausted,
            "aborted": aborted,
            "abort_reason": abort_reason,
            "failure_samples": failure_samples,
        }

    try:
        for corp_code, year, reprt_code in pending:
            try:
                result = ingest_dart_report(
                    conn,
                    client,
                    store,
                    settings,
                    corp_code=corp_code,
                    bsns_year=str(year),
                    reprt_code=reprt_code,
                    today=effective_today,
                )
            except QuotaExhausted as exc:
                # Clean stop, not a failure: today's budget is spent, every
                # committed slot persists, and the next run resumes here.
                quota_exhausted = True
                logger.info("bootstrap paused on quota: %s", exc)
                break
            except DartError as exc:
                # Per-slot failure (transport/http/vendor/normalize/integrity):
                # ingest_dart_report already recorded the slot run as failed.
                failures += 1
                consecutive_failures += 1
                if len(failure_samples) < 5:
                    failure_samples.append(f"{corp_code}/{year}/{reprt_code}: {exc}")
                logger.warning(
                    "bootstrap slot %s/%s/%s failed: %s", corp_code, year, reprt_code, exc
                )
                if isinstance(exc, VendorStatusError) and exc.status in FATAL_VENDOR_STATUSES:
                    aborted = True
                    abort_reason = f"fatal vendor status {exc.status}"
                    break
                if consecutive_failures >= max_consecutive_failures:
                    aborted = True
                    abort_reason = f"{consecutive_failures} consecutive slot failures"
                    break
                continue
            consecutive_failures = 0
            completed += 1
            fetched += result.fetched
            cached += result.cached
            if completed % _PROGRESS_EVERY == 0:
                emit(
                    f"bootstrap progress: {already_collected + completed}/{total_slots} slots "
                    f"collected (+{completed} this run, {failures} failed, {fetched} calls)"
                )
    except Exception as exc:
        _finish_run(conn, run_id, "failed", {**detail(), "error": f"unexpected: {exc!r}"})
        raise

    remaining = len(pending) - completed
    outcome = "quota_exhausted" if quota_exhausted else ("failed" if aborted else "complete")
    _finish_run(conn, run_id, outcome, detail())

    eta_days = -(-remaining // settings.daily_api_budget) if remaining else 0
    if quota_exhausted:
        emit(
            f"bootstrap paused: daily quota exhausted - {completed} slots collected this run "
            f"({fetched} calls), {remaining}/{total_slots} slots remain; "
            f"ETA ~{eta_days} day(s) at {settings.daily_api_budget} calls/day "
            "(rerun tomorrow to resume)"
        )
    elif aborted:
        emit(
            f"bootstrap aborted: {abort_reason} - {completed} slots collected this run, "
            f"{failures} failure(s); {remaining}/{total_slots} slots remain"
        )
    else:
        emit(
            f"bootstrap complete: {completed} slots collected this run "
            f"({fetched} fetched, {cached} cached), {failures} failure(s); "
            f"coverage {total_slots - remaining}/{total_slots}"
        )
    return BootstrapResult(
        run_id=run_id,
        targets=len(targets),
        years=years,
        reprt_codes=codes,
        total_slots=total_slots,
        already_collected=already_collected,
        completed=completed,
        fetched=fetched,
        cached=cached,
        failures=failures,
        remaining=remaining,
        quota_exhausted=quota_exhausted,
        aborted=aborted,
        failure_samples=tuple(failure_samples),
    )


def _bootstrap_targets(conn: sqlite3.Connection) -> list[str]:
    """corp_codes of the bootstrap universe: has a security AND profile class Y/K."""
    return [
        row[0]
        for row in conn.execute(
            "SELECT DISTINCT c.corp_code FROM l1b_corporation c"
            " JOIN l1b_security s ON s.corporation_id = c.id"
            " JOIN l1b_corporation_profile p ON p.corporation_id = c.id"
            " WHERE p.corp_class IN ('Y', 'K')"
            " ORDER BY c.corp_code"
        )
    ]


def _uncollected_slots(
    conn: sqlite3.Connection,
    targets: Sequence[str],
    years: Sequence[int],
    reprt_codes: Sequence[str],
) -> list[tuple[str, int, str]]:
    """Cartesian (corp, year, reprt) slots with no completed raw yet.

    A slot is collected iff l1a_raw_file holds its CFS raw with vendor status 000
    (the data path completed) or ANY OFS raw (the 013 fallback ran - it only
    ever follows a CFS 013). A CFS raw with status 013 but no OFS raw means
    the previous run was interrupted mid-fallback (e.g. quota hit between the
    two calls): the slot stays pending and its retry replays CFS from cache,
    so resume never duplicates a network call.
    """
    data_fingerprints: set[str] = set()
    all_fingerprints: set[str] = set()
    for fingerprint, vendor_status in conn.execute(
        "SELECT request_fingerprint, vendor_status FROM l1a_raw_file"
        " WHERE source = 'dart' AND endpoint = ?",
        (FINANCIALS_ENDPOINT,),
    ):
        all_fingerprints.add(fingerprint)
        if vendor_status == VENDOR_STATUS_OK:
            data_fingerprints.add(fingerprint)
    pending: list[tuple[str, int, str]] = []
    for year in sorted(years, reverse=True):
        for corp_code in targets:
            base = {"corp_code": corp_code, "bsns_year": str(year)}
            for reprt_code in reprt_codes:
                cfs = request_fingerprint({**base, "reprt_code": reprt_code, "fs_div": "CFS"})
                if cfs in data_fingerprints:
                    continue
                ofs = request_fingerprint({**base, "reprt_code": reprt_code, "fs_div": "OFS"})
                if ofs in all_fingerprints:
                    continue
                pending.append((corp_code, year, reprt_code))
    return pending


# ------------------------------------------------- CLI read helpers (todo 16)
#
# Read-only queries the presentation layer composes for `status` / market
# ingest. The CLI itself never writes SQL.


@dataclass(frozen=True)
class CollectionStatus:
    """Quota + bootstrap coverage snapshot for `mystock status`."""

    dart_quota_remaining: int
    dart_daily_budget: int
    targets: int  # listed (Y/K) corporations in the bootstrap universe
    total_slots: int
    collected_slots: int

    @property
    def coverage_pct(self) -> float:
        """Collected share of the bootstrap universe, 0..100."""
        if self.total_slots == 0:
            return 0.0
        return self.collected_slots / self.total_slots * 100


def collection_status(
    conn: sqlite3.Connection, settings: Settings, *, today: date | None = None
) -> CollectionStatus:
    """Quota remaining today + coverage of the full bootstrap slot universe."""
    effective_today = today or _kst_today()
    budget = CallBudget(
        conn,
        source="dart",
        daily_budget=settings.daily_api_budget,
        today=(lambda: effective_today),
    )
    targets = _bootstrap_targets(conn)
    years = tuple(range(BOOTSTRAP_START_YEAR, effective_today.year + 1))
    pending = _uncollected_slots(conn, targets, years, BOOTSTRAP_REPRT_CODES)
    total = len(targets) * len(years) * len(BOOTSTRAP_REPRT_CODES)
    return CollectionStatus(
        dart_quota_remaining=budget.remaining(),
        dart_daily_budget=settings.daily_api_budget,
        targets=len(targets),
        total_slots=total,
        collected_slots=total - len(pending),
    )


def listed_stock_codes(conn: sqlite3.Connection) -> list[str]:
    """All known stock codes (drives OHLCV backfill in `ingest market`)."""
    return [
        row[0]
        for row in conn.execute("SELECT stock_code FROM l1b_security ORDER BY stock_code")
    ]


def latest_ingestion_runs(conn: sqlite3.Connection, *, limit: int = 5) -> list[dict]:
    """Most recent l1a_ingestion_run rows as plain dicts (status display only)."""
    rows = conn.execute(
        "SELECT id, source, kind, outcome, started_at, finished_at, detail_json"
        " FROM l1a_ingestion_run ORDER BY id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [
        {
            "id": row[0],
            "source": row[1],
            "kind": row[2],
            "outcome": row[3],
            "started_at": row[4],
            "finished_at": row[5],
            "detail_json": row[6],
        }
        for row in rows
    ]
