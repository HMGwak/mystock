"""Compute engine (plan todo 13): snapshot selection + atomic l2_compute_run publish.

Pipeline per run:
  1. Layer1Reader selects L1 facts under the SnapshotSpec: only filings with
     accepted_at <= available_as_of (look-ahead prevention) AND ingested
     (created_at) <= ingested_through, latest filing per
     (corporation, business_year, report_code) honoring scope_order
     (restatement_policy="latest_available": an amendment accepted before
     as_of replaces the original; one accepted after as_of never leaks in).
  2. AccountResolver (pure, versioned) resolves canonical metrics;
     compute_company_indicators (pure) evaluates the full catalog.
  3. ONE transaction publishes l2_compute_run(status="complete") + every
     l2_indicator_value row - partial publication is impossible by construction.

Failure doctrine: an unexpected exception anywhere in selection/compute marks
the WHOLE run failed (one l2_compute_run row, status="failed", detail_json with
the error) and publishes ZERO l2_indicator_value rows. A missing value is a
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

import hashlib
import json
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Final, Literal

from mystock.compute.account_mapping import ACCOUNT_MAP_VERSION, AccountResolver
from mystock.compute.catalog import (
    ALL_DEFINITIONS,
    FORMULA_SET_VERSION,
    L2A_CODES,
    L2B_CODES,
    VALUATION_CODES,
)
from mystock.compute.context import (
    IndicatorContext,
    IndicatorDefinition,
    IndicatorResult,
    SnapshotSpec,
    Subject,
    compute_company_indicators,
    metric_observations,
)
from mystock.compute.reader import Layer1Reader
from mystock.compute.timestamps import iso
from mystock.domain.facts import FinancialFact
from mystock.domain.identifiers import (
    ComputeRunId,
    CorporationId,
    SecurityId,
)

# L2a/L2b split by input source:
# - "l2a": first-order indicators from L1b (statements + market observations)
# - "l2b": second-order / non-L1b indicators (empty in v1)
# - "all": both layers (same as l2a while L2b is empty)
LayerSelection = Literal["all", "l2a", "l2b"]

assert VALUATION_CODES <= L2A_CODES  # price_to_* are L1b-derived → L2a
assert not (L2A_CODES & L2B_CODES)


def _utc_now() -> datetime:
    return datetime.now(UTC)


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
        "available_as_of": iso(snapshot.available_as_of),
        "ingested_through": iso(snapshot.ingested_through),
        "scope_order": list(snapshot.scope_order),
        "restatement_policy": snapshot.restatement_policy,
        "formula_set_version": FORMULA_SET_VERSION,
        "account_map_version": ACCOUNT_MAP_VERSION,
        "account_value_ids": sorted(v for ids in value_ids.values() for v in ids),
        "price_daily_rowids": sorted(
            v for dates in market_ids.values() for ids in dates.values() for v in ids
        ),
        "subjects": sorted(int(corp) for corp in facts),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _selection_policy_json(snapshot: SnapshotSpec, layer: LayerSelection) -> str:
    return json.dumps(
        {
            "available_as_of": iso(snapshot.available_as_of),
            "ingested_through": iso(snapshot.ingested_through),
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
    "INSERT INTO l2_indicator_value (compute_run_id, subject_kind, subject_id,"
    " indicator_code, basis, value_text, status, reason_code, input_refs_json,"
    " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)

_RUN_INSERT: Final = (
    "INSERT INTO l2_compute_run (available_as_of, ingested_through,"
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
                "price_daily_rowids": market or [],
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

    ``layer`` selects which definition layer is published: "l2a" (first-order
    indicators derived from L1b facts — corporation fundamentals AND
    security-subject valuation ratios), "l2b" (second-order / non-L1b
    indicators; empty in v1), or "all" (both). The requested layer is recorded
    in l2_compute_run.selection_policy_json.

    On ANY unexpected exception the run is recorded as failed (separate
    transaction, zero l2_indicator_value rows) and the exception is swallowed
    into detail_json - callers distinguish outcomes via l2_compute_run.status.
    """
    reader = reader if reader is not None else Layer1Reader(conn)
    resolver = resolver if resolver is not None else AccountResolver()
    catalog = tuple(definitions) if definitions is not None else ALL_DEFINITIONS
    if layer != "all":
        wanted: frozenset[str] = L2A_CODES if layer == "l2a" else L2B_CODES
        catalog = tuple(d for d in catalog if d.code in wanted)
    started_at = iso(now())

    try:
        rows, fingerprint = _compute_all(reader, resolver, catalog, snapshot)
    except Exception as exc:  # noqa: BLE001 - run-level failure is the contract
        with conn:
            cursor = conn.execute(
                _RUN_INSERT,
                (
                    iso(snapshot.available_as_of),
                    iso(snapshot.ingested_through),
                    FORMULA_SET_VERSION,
                    ACCOUNT_MAP_VERSION,
                    _selection_policy_json(snapshot, layer),
                    "0" * 64,  # no trustworthy fingerprint for a failed run
                    "failed",
                    json.dumps({"error": f"{type(exc).__name__}: {exc}"}),
                    started_at,
                    iso(now()),
                ),
            )
        return ComputeRunId(cursor.lastrowid)

    created_at = iso(now())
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
                    iso(snapshot.available_as_of),
                    iso(snapshot.ingested_through),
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
                iso(snapshot.available_as_of),
                iso(snapshot.ingested_through),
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
    """One l2_compute_run row as the CLI displays it."""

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
    """The requested run, else the most recent l2_compute_run; None if none exist."""
    if run_id is not None:
        row = conn.execute(
            "SELECT id, available_as_of, status, input_fingerprint, started_at,"
            " finished_at, detail_json FROM l2_compute_run WHERE id = ?",
            (run_id,),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT id, available_as_of, status, input_fingerprint, started_at,"
            " finished_at, detail_json FROM l2_compute_run ORDER BY id DESC LIMIT 1"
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
