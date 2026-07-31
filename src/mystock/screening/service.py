"""Screening engine (plan todo 14).

Reads Layer 2 ONLY: l2_indicator_value rows from one complete l2_compute_run.
Never touches L1 tables. Flow:

    pick l2_compute_run (explicit id, else latest status='complete')
    -> load corporation-subject indicator values
    -> apply filters (status != 'ok' handled by each rule's missing policy)
    -> sum binary term scores
    -> persist l2_screen_run (canonical spec_json + spec_sha256) + l2_screen_result
       (passed, rank among passed, score_text, details_json evidence)

One transaction publishes the whole screen run - partial runs are never
visible.
"""

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

from mystock.domain.identifiers import CorporationId
from mystock.screening.models import (
    FilterRule,
    ScorecardSpec,
    canonical_json,
    spec_sha256,
)
from mystock.screening.universe import (
    DEFAULT_UNIVERSE,
    build_default_universe,
    classify_preferred,
)


class ScreeningError(RuntimeError):
    """No usable compute run, or an explicitly requested run is unusable."""


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _iso(moment: datetime) -> str:
    return moment.isoformat()


class _IndicatorCell:
    """One l2_indicator_value row as the engine sees it."""

    __slots__ = ("reason_code", "status", "value")

    def __init__(self, status: str, value_text: str | None, reason_code: str | None) -> None:
        self.status = status
        self.value = Decimal(value_text) if status == "ok" and value_text is not None else None
        self.reason_code = reason_code


def _select_compute_run(conn: sqlite3.Connection, compute_run_id: int | None) -> int:
    """Explicit run must exist and be complete; default is the LATEST complete
    run by id, so a superseded or failed run is never picked accidentally."""
    if compute_run_id is not None:
        row = conn.execute(
            "SELECT status FROM l2_compute_run WHERE id = ?", (compute_run_id,)
        ).fetchone()
        if row is None:
            raise ScreeningError(f"l2_compute_run {compute_run_id} does not exist")
        if row[0] != "complete":
            raise ScreeningError(
                f"l2_compute_run {compute_run_id} is not complete (status={row[0]})"
            )
        return compute_run_id
    row = conn.execute(
        "SELECT id FROM l2_compute_run WHERE status = 'complete' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if row is None:
        raise ScreeningError("no complete l2_compute_run; run compute first")
    return int(row[0])


def _load_values(
    conn: sqlite3.Connection, compute_run_id: int
) -> dict[CorporationId, dict[str, _IndicatorCell]]:
    rows = conn.execute(
        "SELECT subject_id, indicator_code, status, value_text, reason_code"
        " FROM l2_indicator_value"
        " WHERE compute_run_id = ? AND subject_kind = 'corporation'",
        (compute_run_id,),
    ).fetchall()
    values: dict[CorporationId, dict[str, _IndicatorCell]] = {}
    for subject_id, code, status, value_text, reason_code in rows:
        values.setdefault(CorporationId(int(subject_id)), {})[code] = _IndicatorCell(
            status, value_text, reason_code
        )

    # Compute publishes valuation indicators per security. Project each common
    # security's values onto its corporation so corporation-level scorecards
    # can consume PER/PBR/PSR/PCR. Never choose arbitrarily when a corporation
    # has multiple common securities with conflicting values.
    security_rows = conn.execute(
        "SELECT s.corporation_id, s.stock_code, s.security_name,"
        " iv.indicator_code, iv.status, iv.value_text, iv.reason_code"
        " FROM l2_indicator_value iv"
        " JOIN l1b_security s ON s.id = iv.subject_id"
        " WHERE iv.compute_run_id = ? AND iv.subject_kind = 'security'"
        " AND s.corporation_id IS NOT NULL"
        " ORDER BY s.corporation_id, s.stock_code, iv.indicator_code",
        (compute_run_id,),
    ).fetchall()
    candidates: dict[tuple[CorporationId, str], list[_IndicatorCell]] = {}
    for corp_id, stock_code, security_name, code, status, value_text, reason_code in security_rows:
        if classify_preferred(security_name, None, stock_code) is not None:
            continue
        key = (CorporationId(int(corp_id)), code)
        candidates.setdefault(key, []).append(_IndicatorCell(status, value_text, reason_code))
    for (corp_id, code), cells in candidates.items():
        signatures = {(cell.status, cell.value, cell.reason_code) for cell in cells}
        cell = (
            cells[0]
            if len(signatures) == 1
            else _IndicatorCell("missing", None, "ambiguous_security_values")
        )
        values.setdefault(corp_id, {}).setdefault(code, cell)
    return values


FilterOutcome = Literal["pass", "fail", "missing_fail", "missing_pass", "neutral"]


def _apply_filter(
    rule: FilterRule, cell: _IndicatorCell | None
) -> tuple[FilterOutcome, bool]:
    """Return (recorded outcome, contribution to the pass decision)."""
    if cell is None or cell.value is None:
        if rule.missing == "fail":
            return "missing_fail", False
        if rule.missing == "pass":
            return "missing_pass", True
        return "neutral", True  # abstains: no pass/fail contribution
    return ("pass", True) if rule.compare(cell.value) else ("fail", False)


def _filter_evidence(rule: FilterRule, cell: _IndicatorCell | None, outcome: str) -> dict:
    return {
        "indicator": rule.indicator,
        "operator": rule.operator,
        "operand": str(rule.operand),
        "operand_upper": str(rule.operand_upper) if rule.operand_upper is not None else None,
        "missing_policy": rule.missing,
        "outcome": outcome,
        "value": str(cell.value) if cell is not None and cell.value is not None else None,
        "status": cell.status if cell is not None else "missing",
        "reason_code": cell.reason_code if cell is not None else "no_indicator_row",
    }


def _evaluate(
    spec: ScorecardSpec, cells: dict[str, _IndicatorCell]
) -> tuple[bool, Decimal, dict]:
    """Pure per-corporation decision: (passed, total_score, details)."""
    filter_details = []
    passed = True
    for rule in spec.filters:
        cell = cells.get(rule.indicator)
        outcome, ok = _apply_filter(rule, cell)
        filter_details.append(_filter_evidence(rule, cell, outcome))
        if not ok:
            passed = False

    term_details = []
    total = Decimal(0)
    for term in spec.terms:
        cell = cells.get(term.indicator)
        if cell is None or cell.value is None:
            score = term.missing_score
            outcome = "missing"
        elif term.condition.compare(cell.value):
            score = term.weight
            outcome = "pass"
        else:
            score = Decimal(0)
            outcome = "fail"
        total += score
        term_details.append(
            {
                "indicator": term.indicator,
                "weight": str(term.weight),
                "outcome": outcome,
                "score": str(score),
                "value": str(cell.value) if cell is not None and cell.value is not None else None,
                "status": cell.status if cell is not None else "missing",
                "reason_code": cell.reason_code if cell is not None else "no_indicator_row",
            }
        )
    details = {"filters": filter_details, "terms": term_details, "total_score": str(total)}
    return passed, total, details


def run_screen(
    conn: sqlite3.Connection,
    spec: ScorecardSpec,
    *,
    compute_run_id: int | None = None,
    now: Callable[[], datetime] = _utc_now,
) -> int:
    """Screen all corporations in one compute run. Returns the l2_screen_run id.

    The run and every result row commit in a single transaction. Ranking is
    deterministic: score descending, corporation_id ascending as tiebreak;
    only passed corporations get a rank.
    """
    run_id = _select_compute_run(conn, compute_run_id)
    values = _load_values(conn, run_id)

    # Universe composition (todo 15): only corporations in the named universe
    # are screened; every excluded corporation present in this compute run
    # gets a l2_screen_result row with the recorded exclusion reasons.
    included: frozenset[CorporationId] | None = None
    exclusion_reasons: dict[CorporationId, list[dict]] = {}
    if spec.universe is not None:
        if spec.universe != DEFAULT_UNIVERSE:
            raise ScreeningError(f"unknown universe: {spec.universe!r}")
        universe = build_default_universe(conn)
        included = universe.included
        for ex in universe.exclusions:
            exclusion_reasons.setdefault(ex.corporation_id, []).append(
                {"stock_code": ex.stock_code, "reason": ex.reason, "detail": ex.detail}
            )

    decisions: list[tuple[CorporationId, bool, Decimal | None, dict]] = []
    for corp_id, cells in values.items():
        if included is not None and corp_id not in included:
            reasons = exclusion_reasons.get(corp_id) or [
                {"stock_code": None, "reason": "not_in_universe",
                 "detail": f"corporation not in universe {spec.universe!r}"}
            ]
            decisions.append(
                (corp_id, False, None, {"universe_exclusion": {"reasons": reasons}})
            )
            continue
        decisions.append((corp_id, *_evaluate(spec, cells)))
    # Only passed decisions reach this sort, and those always have a score.
    passed_sorted = sorted(
        (d for d in decisions if d[1]), key=lambda d: (-(d[2] or Decimal(0)), d[0])
    )
    ranks = {corp_id: rank for rank, (corp_id, *_rest) in enumerate(passed_sorted, start=1)}

    created_at = _iso(now())
    with conn:
        cursor = conn.execute(
            "INSERT INTO l2_screen_run (compute_run_id, spec_name, spec_json, spec_sha256,"
            " created_at) VALUES (?, ?, ?, ?, ?)",
            (run_id, spec.name, canonical_json(spec), spec_sha256(spec), created_at),
        )
        screen_run_id = int(cursor.lastrowid)
        conn.executemany(
            "INSERT INTO l2_screen_result (screen_run_id, corporation_id, passed, rank,"
            " score_text, details_json) VALUES (?, ?, ?, ?, ?, ?)",
            [
                (
                    screen_run_id,
                    int(corp_id),
                    1 if passed else 0,
                    ranks.get(corp_id),
                    str(score) if score is not None else None,
                    json.dumps(details, sort_keys=True),
                )
                for corp_id, passed, score, details in decisions
            ],
        )
    return screen_run_id


# ------------------------------------------------- CLI read helpers (todo 16)


@dataclass(frozen=True)
class ScreenRunInfo:
    """One l2_screen_run row as the CLI displays it."""

    id: int
    compute_run_id: int
    spec_name: str
    created_at: str


@dataclass(frozen=True)
class ScreenResultRow:
    """One passed l2_screen_result joined with display names."""

    rank: int
    stock_code: str | None
    corp_name: str
    score_text: str


def latest_screen_run(conn: sqlite3.Connection) -> ScreenRunInfo | None:
    """The most recent l2_screen_run; None when screen has never run."""
    row = conn.execute(
        "SELECT id, compute_run_id, spec_name, created_at"
        " FROM l2_screen_run ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return None
    return ScreenRunInfo(id=row[0], compute_run_id=row[1], spec_name=row[2], created_at=row[3])


def load_screen_results(
    conn: sqlite3.Connection, screen_run_id: int, *, top: int | None = None
) -> list[ScreenResultRow]:
    """Passed results of one screen run, rank-ordered (one row per corporation).

    A corporation with several securities shows its smallest stock code.
    """
    query = (
        "SELECT sr.rank,"
        " (SELECT MIN(s.stock_code) FROM l1b_security s"
        "  WHERE s.corporation_id = sr.corporation_id) AS stock_code,"
        " c.corp_name, sr.score_text"
        " FROM l2_screen_result sr"
        " JOIN l1b_corporation c ON c.id = sr.corporation_id"
        " WHERE sr.screen_run_id = ? AND sr.passed = 1"
        " ORDER BY sr.rank"
    )
    params: tuple[object, ...] = (screen_run_id,)
    if top is not None:
        query += " LIMIT ?"
        params = (screen_run_id, top)
    return [
        ScreenResultRow(rank=row[0], stock_code=row[1], corp_name=row[2], score_text=row[3])
        for row in conn.execute(query, params)
    ]
