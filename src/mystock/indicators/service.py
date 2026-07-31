"""Compute engine (plan todo 13): snapshot selection + atomic compute_run publish.

Pipeline per run:
  1. Layer1Reader selects L1 facts under the SnapshotSpec: only filings with
     accepted_at <= available_as_of (look-ahead prevention) AND ingested
     (created_at) <= ingested_through, latest filing per
     (corporation, business_year, report_code) honoring scope_order
     (restatement_policy="latest_available": an amendment accepted before
     as_of replaces the original; one accepted after as_of never leaks in).
  2. AccountResolver (pure, versioned) resolves canonical metrics;
     compute_company_indicators (pure) evaluates the full catalog.
  3. ONE transaction publishes compute_run(status="complete") + every
     indicator_value row - partial publication is impossible by construction.

Failure doctrine: an unexpected exception anywhere in selection/compute marks
the WHOLE run failed (one compute_run row, status="failed", detail_json with
the error) and publishes ZERO indicator_value rows. A missing value is a
status, never an exception and never a zero.

Scope constraints (plan): old runs are never UPDATEd, there is no manual-edit
path for indicator values, and the engine never reads "latest values" from
previous runs - every run is a full deterministic recompute from L1.

Subject kinds (DDL partial unique indexes + CHECK constraints):
  - fundamentals -> subject_kind="corporation", subject_id=corporation.id
  - valuation (price_to_earnings_ratio/price_to_book_ratio/
    price_to_sales_ratio/price_to_cash_flow_ratio, the only market-data
    consumers) ->
    subject_kind="security", subject_id=security.id, one set per linked
    security. A corporation with no linked security gets fundamentals only;
    a corporation with no profile computes with industry_code=None
    (non-financial) - malformed/missing reference data never crashes a run.
"""

import calendar
import hashlib
import json
import re
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Final, Literal

from mystock.domain.facts import CorporationProfile, FinancialFact, MarketPoint
from mystock.domain.identifiers import (
    ComputeRunId,
    CorporationId,
    SecurityId,
)
from mystock.indicators.accounts import ACCOUNT_MAP_VERSION, AccountResolver
from mystock.indicators.formulas import (
    CATALOG_A,
    CATALOG_B,
    FORMULA_SET_VERSION,
    ValuationDefinition,
)
from mystock.indicators.models import (
    IndicatorContext,
    IndicatorDefinition,
    IndicatorResult,
    SnapshotSpec,
    Subject,
    compute_company_indicators,
    metric_observations,
)

ALL_DEFINITIONS: Final[tuple[IndicatorDefinition, ...]] = (*CATALOG_A, *CATALOG_B)

# Valuation indicators are the only market-data consumers and are published
# per security; everything else is published per corporation.
VALUATION_CODES: Final[frozenset[str]] = frozenset(
    d.code for d in CATALOG_B if isinstance(d, ValuationDefinition)
)

# L2a/L2b split: "statements" (L2a) = financial-statement-derived only;
# "market" (L2b) = market-data-coupled (the 4 price_to_* valuation ratios).
# "all" is the current full-catalog behavior.
LayerSelection = Literal["all", "statements", "market"]

STATEMENT_CODES: Final[frozenset[str]] = frozenset(
    d.code for d in ALL_DEFINITIONS if d.layer == "statements"
)
MARKET_CODES: Final[frozenset[str]] = frozenset(
    d.code for d in ALL_DEFINITIONS if d.layer == "market"
)
assert MARKET_CODES == VALUATION_CODES  # market layer IS the valuation set

_TS_FORMATS: Final = ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d", "%Y%m%d")


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _iso(moment: datetime) -> str:
    """Canonical ISO-8601 UTC text matching the DDL timestamp convention."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"


def _parse_ts(text: str) -> datetime:
    """Parse a stored timestamp (ISO-8601, bare date, or YYYYMMDD) as UTC."""
    text = text.strip()
    for fmt in _TS_FORMATS:
        try:
            parsed = datetime.strptime(text, fmt)
            return parsed.replace(tzinfo=UTC)
        except ValueError:
            continue
    raise ValueError(f"unparseable timestamp: {text!r}")


_QUARTER_LABEL_RE: Final = re.compile(r"^(\d{4})-Q([1-3])$")


def _parse_period_end(text: str, fiscal_month: int | None) -> date:
    """Turn a normalized period label into the formula layer's concrete date.

    DART normalization stores a bare fiscal-year label when the source API has
    no XBRL context dates, and a "YYYY-Qk" quarter label for interim-report
    periods (see ingestion/normalize_dart.py). Resolve both against the
    corporation's fiscal month-end: a quarter label ends (4 - k) x 3 months
    before the fiscal year end of its label year. Directly stored ISO dates
    remain exact.
    """
    label = text.strip()
    month = fiscal_month if fiscal_month is not None else 12
    if len(label) == 4 and label.isdigit():
        return date(int(label), month, calendar.monthrange(int(label), month)[1])
    quarter_match = _QUARTER_LABEL_RE.match(label)
    if quarter_match:
        year, quarter = int(quarter_match.group(1)), int(quarter_match.group(2))
        total_months = year * 12 + (month - 1) - (4 - quarter) * 3
        end_year, end_month_zero = divmod(total_months, 12)
        end_month = end_month_zero + 1
        return date(end_year, end_month, calendar.monthrange(end_year, end_month)[1])
    return date.fromisoformat(label)


class Layer1Reader:
    """Read-only L1 access for the compute engine (one sqlite3 connection).

    Snapshot selection is the engine's look-ahead guard: filings are eligible
    only when accepted_at <= available_as_of AND created_at (ingestion time)
    <= ingested_through; market observations only when trade_date <= as_of AND
    observed_at <= ingested_through (latest observed_at per security+date).
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def load_profile(self) -> dict[CorporationId, CorporationProfile]:
        """corp_code/name + latest-known profile per corporation (may be absent)."""
        profiles: dict[CorporationId, CorporationProfile] = {}
        corp_rows = self._conn.execute(
            "SELECT id, corp_code, corp_name FROM corporation"
        ).fetchall()
        profile_rows = {
            row[0]: row
            for row in self._conn.execute(
                "SELECT corporation_id, corp_class, industry_code, fiscal_month"
                " FROM corporation_profile"
            ).fetchall()
        }
        for corp_id, corp_code, corp_name in corp_rows:
            profile = profile_rows.get(corp_id)
            profiles[CorporationId(corp_id)] = CorporationProfile(
                corporation_id=CorporationId(corp_id),
                corp_code=corp_code,
                name=corp_name,
                corp_class=profile[1] if profile else None,
                industry_code=profile[2] if profile else None,
                fiscal_month=profile[3] if profile else None,
            )
        return profiles

    def load_securities(self) -> dict[CorporationId, tuple[SecurityId, ...]]:
        """Linked securities per corporation (unlinked securities excluded)."""
        result: dict[CorporationId, list[SecurityId]] = {}
        for security_id, corporation_id in self._conn.execute(
            "SELECT id, corporation_id FROM security"
            " WHERE corporation_id IS NOT NULL ORDER BY id"
        ).fetchall():
            result.setdefault(CorporationId(corporation_id), []).append(SecurityId(security_id))
        return {corp: tuple(ids) for corp, ids in result.items()}

    def select_filings(
        self, snapshot: SnapshotSpec
    ) -> dict[CorporationId, tuple[int, ...]]:
        """Snapshot-selected filing ids per corporation.

        Eligibility: accepted_at <= available_as_of (date granularity; rcept_dt
        carries no time) and created_at <= ingested_through. Selection: per
        (business_year, report_code), the best statement scope by scope_order,
        then the latest accepted filing within that scope (restatement policy
        "latest_available": the newest amendment wins; ties break by id).
        """
        as_of_date = snapshot.available_as_of.date()
        rows = self._conn.execute(
            "SELECT id, corporation_id, business_year, report_code, statement_scope,"
            " accepted_at, created_at FROM filing WHERE accepted_at IS NOT NULL"
        ).fetchall()
        scope_rank = {scope: rank for rank, scope in enumerate(snapshot.scope_order)}
        best: dict[tuple[int, str, str], tuple[int, float, int, int]] = {}
        for filing_id, corp_id, year, report_code, scope, accepted_at, created_at in rows:
            if _parse_ts(accepted_at).date() > as_of_date:
                continue  # accepted after the as-of: invisible to this run
            if _parse_ts(created_at) > snapshot.ingested_through:
                continue  # ingested after the cutoff: invisible to this run
            rank = scope_rank.get(scope, len(scope_rank))
            key = (corp_id, year, report_code)
            # min() wins: lowest scope rank, then LATEST acceptance, then highest id.
            candidate = (rank, -_parse_ts(accepted_at).timestamp(), -filing_id, filing_id)
            if key not in best or candidate < best[key]:
                best[key] = candidate
        selected: dict[CorporationId, list[int]] = {}
        for (corp_id, _, _), (_, _, _, filing_id) in best.items():
            selected.setdefault(CorporationId(corp_id), []).append(filing_id)
        return {corp: tuple(sorted(ids)) for corp, ids in selected.items()}

    def load_financial_facts(
        self, snapshot: SnapshotSpec
    ) -> tuple[
        dict[CorporationId, tuple[FinancialFact, ...]],
        dict[tuple[int, str], tuple[int, ...]],
    ]:
        """Snapshot-selected facts per corporation + receipt_no -> account_value ids.

        The id map lets the engine translate IndicatorResult.evidence_ids
        (receipt numbers) into L1 account_value ids for input_refs_json.
        Rows with NULL amount are skipped: missing stays missing, never zero.
        """
        selected = self.select_filings(snapshot)
        facts: dict[CorporationId, list[FinancialFact]] = {}
        value_ids: dict[tuple[int, str], list[int]] = {}
        for corp_id, filing_ids in selected.items():
            placeholders = ",".join("?" for _ in filing_ids)
            rows = self._conn.execute(
                "SELECT av.id, f.receipt_no, f.report_code, f.business_year,"
                " av.statement_scope, rp.statement_kind, av.source_account_id,"
                " av.account_name, av.account_detail, rp.value_semantics,"
                " rp.period_role, rp.period_start, rp.period_end, av.amount_text,"
                " av.currency, av.unit_multiplier, av.source_value_text,"
                " cp.fiscal_month"
                " FROM account_value av"
                " JOIN report_period rp ON rp.id = av.report_period_id"
                " JOIN filing f ON f.id = rp.filing_id"
                " LEFT JOIN corporation_profile cp ON cp.corporation_id = f.corporation_id"
                f" WHERE f.id IN ({placeholders}) AND av.amount_text IS NOT NULL"
                " ORDER BY av.id",
                filing_ids,
            ).fetchall()
            for row in rows:
                (
                    value_id,
                    receipt_no,
                    report_code,
                    business_year,
                    scope,
                    statement_kind,
                    account_id,
                    account_name,
                    account_detail,
                    semantics,
                    period_role,
                    period_start,
                    period_end,
                    amount_text,
                    currency,
                    unit_multiplier,
                    source_value_text,
                    fiscal_month,
                ) = row
                amount = Decimal(amount_text) * (unit_multiplier or 1)
                facts.setdefault(corp_id, []).append(
                    FinancialFact(
                        corporation_id=corp_id,
                        receipt_no=receipt_no,
                        report_code=report_code,
                        business_year=int(business_year),
                        statement_scope=scope,
                        statement_kind=statement_kind,
                        source_account_id=account_id,
                        account_name=account_name,
                        account_detail=account_detail,
                        value_semantics=semantics,
                        period_role=period_role,
                        period_start=date.fromisoformat(period_start) if period_start else None,
                        period_end=_parse_period_end(period_end, fiscal_month),
                        amount=amount,
                        currency=currency or "",
                        unit_multiplier=unit_multiplier or 1,
                        source_value_text=source_value_text,
                    )
                )
                value_ids.setdefault((corp_id, receipt_no), []).append(value_id)
        return (
            {corp: tuple(f) for corp, f in facts.items()},
            {key: tuple(ids) for key, ids in value_ids.items()},
        )

    def load_market_points(
        self, snapshot: SnapshotSpec
    ) -> tuple[
        dict[SecurityId, tuple[MarketPoint, ...]],
        dict[SecurityId, dict[date, tuple[int, ...]]],
    ]:
        """Latest-observed market points per security + obs ids per trade date.

        Only points with a close price are usable (a NULL close is malformed,
        never zero-filled); the same selection drives input_refs provenance.
        """
        as_of = snapshot.available_as_of.date().isoformat()
        through = _iso(snapshot.ingested_through)
        rows = self._conn.execute(
            "SELECT id, security_id, trade_date, close_text, market_cap_text,"
            " listed_shares_text, currency"
            " FROM ("
            "   SELECT mo.*, ROW_NUMBER() OVER ("
            "     PARTITION BY security_id, trade_date"
            "     ORDER BY julianday(observed_at) DESC, id DESC"
            "   ) AS recency_rank"
            "   FROM market_observation mo"
            "   WHERE trade_date <= ? AND julianday(observed_at) <= julianday(?)"
            " )"
            " WHERE recency_rank = 1 AND close_text IS NOT NULL"
            " ORDER BY security_id, trade_date",
            (as_of, through),
        ).fetchall()
        points: dict[SecurityId, list[MarketPoint]] = {}
        ids_by_date: dict[SecurityId, dict[date, list[int]]] = {}
        for obs_id, security_id, trade_date, close, marcap, shares, currency in rows:
            day = date.fromisoformat(trade_date)
            points.setdefault(SecurityId(security_id), []).append(
                MarketPoint(
                    security_id=SecurityId(security_id),
                    trade_date=day,
                    close=Decimal(close),
                    market_cap=Decimal(marcap) if marcap is not None else None,
                    listed_shares=Decimal(shares) if shares is not None else None,
                    currency=currency or "KRW",
                )
            )
            ids_by_date.setdefault(SecurityId(security_id), {}).setdefault(day, []).append(obs_id)
        market = {
            sec: {day: tuple(ids) for day, ids in dates.items()}
            for sec, dates in ids_by_date.items()
        }
        return ({sec: tuple(p) for sec, p in points.items()}, market)


def _input_fingerprint(
    snapshot: SnapshotSpec,
    facts: dict[CorporationId, tuple[FinancialFact, ...]],
    value_ids: dict[tuple[int, str], tuple[int, ...]],
    market_ids: dict[SecurityId, dict[date, tuple[int, ...]]],
) -> str:
    """sha256 over the exact selected L1 inputs + policy + versions.

    Identical selections produce identical fingerprints; a rerun over the same
    L1 state is detectable, and any new amendment/market row that enters the
    selection changes it. Non-selected rows never influence the hash.
    """
    payload = {
        "available_as_of": _iso(snapshot.available_as_of),
        "ingested_through": _iso(snapshot.ingested_through),
        "scope_order": list(snapshot.scope_order),
        "restatement_policy": snapshot.restatement_policy,
        "formula_set_version": FORMULA_SET_VERSION,
        "account_map_version": ACCOUNT_MAP_VERSION,
        "account_value_ids": sorted(v for ids in value_ids.values() for v in ids),
        "market_observation_ids": sorted(
            v for dates in market_ids.values() for ids in dates.values() for v in ids
        ),
        "subjects": sorted(int(corp) for corp in facts),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _selection_policy_json(snapshot: SnapshotSpec, layer: LayerSelection) -> str:
    return json.dumps(
        {
            "available_as_of": _iso(snapshot.available_as_of),
            "ingested_through": _iso(snapshot.ingested_through),
            "scope_order": list(snapshot.scope_order),
            "restatement_policy": snapshot.restatement_policy,
            "layer": layer,
        },
        sort_keys=True,
    )


def _value_row(
    run_id: int,
    result: IndicatorResult,
    subject_kind: str,
    subject_id: int,
    input_refs: dict[str, list[int]],
    created_at: str,
) -> tuple[object, ...]:
    return (
        run_id,
        subject_kind,
        subject_id,
        result.code,
        result.basis,
        str(result.value) if result.status == "ok" and result.value is not None else None,
        result.status,
        result.reason_code,
        json.dumps(input_refs, sort_keys=True),
        created_at,
    )


_VALUE_INSERT: Final = (
    "INSERT INTO indicator_value (compute_run_id, subject_kind, subject_id,"
    " indicator_code, basis, value_text, status, reason_code, input_refs_json,"
    " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)

_RUN_INSERT: Final = (
    "INSERT INTO compute_run (available_as_of, ingested_through,"
    " formula_set_version, account_map_version, selection_policy_json,"
    " input_fingerprint, status, detail_json, started_at, finished_at)"
    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def _compute_all(
    reader: Layer1Reader,
    resolver: AccountResolver,
    definitions: tuple[IndicatorDefinition, ...],
    snapshot: SnapshotSpec,
) -> tuple[list[tuple[str, int, IndicatorResult, dict[str, list[int]]]], str]:
    """Pure-of-writes phase: select, resolve, compute. Returns rows + fingerprint."""
    profiles = reader.load_profile()
    securities = reader.load_securities()
    facts_by_corp, value_ids = reader.load_financial_facts(snapshot)
    market_by_security, market_ids = reader.load_market_points(snapshot)

    fundamental_defs = tuple(d for d in definitions if d.code not in VALUATION_CODES)
    valuation_defs = tuple(d for d in definitions if d.code in VALUATION_CODES)

    rows: list[tuple[str, int, IndicatorResult, dict[str, list[int]]]] = []
    for corp_id in sorted(facts_by_corp):
        facts = facts_by_corp[corp_id]
        observations = metric_observations(resolver.resolve(facts))
        profile = profiles.get(corp_id)
        subject = Subject(corporation_id=corp_id)

        def refs(
            result: IndicatorResult,
            market: list[int] | None = None,
            corp: CorporationId = corp_id,
        ) -> dict[str, list[int]]:
            account_refs = sorted(
                {
                    value_id
                    for receipt in result.evidence_ids
                    for value_id in value_ids.get((corp, receipt), ())
                }
            )
            return {
                "account_value_ids": account_refs,
                "market_observation_ids": market or [],
            }

        context = IndicatorContext(
            subject=subject,
            industry_code=profile.industry_code if profile else None,
            fiscal_month=profile.fiscal_month if profile else None,
            snapshot=snapshot,
            metrics=observations,
        )
        for result in compute_company_indicators(context, fundamental_defs):
            rows.append(("corporation", int(corp_id), result, refs(result)))

        for security_id in securities.get(corp_id, ()):
            security_context = IndicatorContext(
                subject=Subject(corporation_id=corp_id, security_id=security_id),
                industry_code=profile.industry_code if profile else None,
                fiscal_month=profile.fiscal_month if profile else None,
                snapshot=snapshot,
                metrics=observations,
                market=market_by_security.get(security_id, ()),
            )
            for result in compute_company_indicators(security_context, valuation_defs):
                market_refs = sorted(
                    market_ids.get(security_id, {}).get(result.effective_date, ())
                )
                rows.append(("security", int(security_id), result, refs(result, market_refs)))

    fingerprint = _input_fingerprint(snapshot, facts_by_corp, value_ids, market_ids)
    return rows, fingerprint


def recompute_indicators(
    conn: sqlite3.Connection,
    snapshot: SnapshotSpec,
    *,
    reader: Layer1Reader | None = None,
    resolver: AccountResolver | None = None,
    definitions: Iterable[IndicatorDefinition] | None = None,
    layer: LayerSelection = "all",
    now: Callable[[], datetime] = _utc_now,
) -> ComputeRunId:
    """Run one full recompute and publish it atomically. Returns the run id.

    ``layer`` selects which definition layer is published: "statements" (L2a,
    corporation-subject rows only, zero security-subject rows), "market" (L2b,
    only the market-data-coupled valuation ratios), or "all" (both, the
    current default). The requested layer is recorded in
    compute_run.selection_policy_json.

    On ANY unexpected exception the run is recorded as failed (separate
    transaction, zero indicator_value rows) and the exception is swallowed
    into detail_json - callers distinguish outcomes via compute_run.status.
    """
    reader = reader if reader is not None else Layer1Reader(conn)
    resolver = resolver if resolver is not None else AccountResolver()
    catalog = tuple(definitions) if definitions is not None else ALL_DEFINITIONS
    if layer != "all":
        wanted: frozenset[str] = STATEMENT_CODES if layer == "statements" else MARKET_CODES
        catalog = tuple(d for d in catalog if d.code in wanted)
    started_at = _iso(now())

    try:
        rows, fingerprint = _compute_all(reader, resolver, catalog, snapshot)
    except Exception as exc:  # noqa: BLE001 - run-level failure is the contract
        with conn:
            cursor = conn.execute(
                _RUN_INSERT,
                (
                    _iso(snapshot.available_as_of),
                    _iso(snapshot.ingested_through),
                    FORMULA_SET_VERSION,
                    ACCOUNT_MAP_VERSION,
                    _selection_policy_json(snapshot, layer),
                    "0" * 64,  # no trustworthy fingerprint for a failed run
                    "failed",
                    json.dumps({"error": f"{type(exc).__name__}: {exc}"}),
                    started_at,
                    _iso(now()),
                ),
            )
        return ComputeRunId(cursor.lastrowid)

    created_at = _iso(now())
    ok_count = sum(1 for _, _, result, _ in rows if result.status == "ok")
    if rows and ok_count == 0:
        # Loud failure, not a silent no-op: subjects were selected and every
        # definition ran, yet nothing produced a usable value - something
        # upstream (ingestion provenance, account map, selection) is broken.
        # A run with NO selected subjects at all stays 'complete' (empty
        # universe is a legitimate empty result, not wrong output).
        status_counts: dict[str, int] = {}
        for _, _, result, _ in rows:
            status_counts[result.status] = status_counts.get(result.status, 0) + 1
        with conn:
            cursor = conn.execute(
                _RUN_INSERT,
                (
                    _iso(snapshot.available_as_of),
                    _iso(snapshot.ingested_through),
                    FORMULA_SET_VERSION,
                    ACCOUNT_MAP_VERSION,
                    _selection_policy_json(snapshot, layer),
                    fingerprint,
                    "failed",
                    json.dumps(
                        {
                            "error": "zero_ok_values: every computed indicator "
                            "returned a non-ok status; refusing to publish an "
                            "all-empty run as complete",
                            "indicator_statuses": status_counts,
                        },
                        sort_keys=True,
                    ),
                    started_at,
                    created_at,
                ),
            )
        return ComputeRunId(cursor.lastrowid)

    with conn:  # single transaction: the run and all its values commit together
        cursor = conn.execute(
            _RUN_INSERT,
            (
                _iso(snapshot.available_as_of),
                _iso(snapshot.ingested_through),
                FORMULA_SET_VERSION,
                ACCOUNT_MAP_VERSION,
                _selection_policy_json(snapshot, layer),
                fingerprint,
                "complete",
                None,
                started_at,
                created_at,
            ),
        )
        run_id = int(cursor.lastrowid)
        conn.executemany(
            _VALUE_INSERT,
            [
                _value_row(run_id, result, kind, subject_id, refs, created_at)
                for kind, subject_id, result, refs in rows
            ],
        )
    return ComputeRunId(run_id)


# ------------------------------------------------- CLI read helpers (todo 16)


@dataclass(frozen=True)
class ComputeRunInfo:
    """One compute_run row as the CLI displays it."""

    id: int
    available_as_of: str
    status: str
    input_fingerprint: str
    started_at: str
    finished_at: str
    detail_json: str | None


def latest_compute_run(
    conn: sqlite3.Connection, run_id: int | None = None
) -> ComputeRunInfo | None:
    """The requested run, else the most recent compute_run; None if none exist."""
    if run_id is not None:
        row = conn.execute(
            "SELECT id, available_as_of, status, input_fingerprint, started_at,"
            " finished_at, detail_json FROM compute_run WHERE id = ?",
            (run_id,),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT id, available_as_of, status, input_fingerprint, started_at,"
            " finished_at, detail_json FROM compute_run ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if row is None:
        return None
    return ComputeRunInfo(
        id=row[0],
        available_as_of=row[1],
        status=row[2],
        input_fingerprint=row[3],
        started_at=row[4],
        finished_at=row[5],
        detail_json=row[6],
    )
