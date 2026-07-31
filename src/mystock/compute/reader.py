"""Layer1Reader: read-only L1 access for the compute engine (compute/engine.py).

Snapshot selection is the engine's look-ahead guard: filings are eligible
only when accepted_at <= available_as_of AND created_at (ingestion time) <=
ingested_through; market observations only when trade_date <= as_of AND
observed_at <= ingested_through (latest observed_at per security+date).

No writes anywhere in this module - one sqlite3 connection, SELECT only.
"""

import calendar
import re
import sqlite3
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Final

from mystock.compute.context import SnapshotSpec
from mystock.domain.facts import CorporationProfile, FinancialFact, MarketPoint
from mystock.domain.identifiers import CorporationId, SecurityId

_TS_FORMATS: Final = ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%d", "%Y%m%d")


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
    periods (see db/ingestion/dart/normalize.py). Resolve both against the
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
            "SELECT id, corp_code, corp_name FROM l1b_corporation"
        ).fetchall()
        profile_rows = {
            row[0]: row
            for row in self._conn.execute(
                "SELECT corporation_id, corp_class, industry_code, fiscal_month"
                " FROM l1b_corporation_profile"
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
            "SELECT id, corporation_id FROM l1b_security"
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
            " accepted_at, created_at FROM l1b_filing WHERE accepted_at IS NOT NULL"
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
        """Snapshot-selected facts per corporation + receipt_no -> l1b_account_value ids.

        The id map lets the engine translate IndicatorResult.evidence_ids
        (receipt numbers) into L1 l1b_account_value ids for input_refs_json.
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
                " FROM l1b_account_value av"
                " JOIN l1b_report_period rp ON rp.id = av.report_period_id"
                " JOIN l1b_filing f ON f.id = rp.filing_id"
                " LEFT JOIN l1b_corporation_profile cp ON cp.corporation_id = f.corporation_id"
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
        """Market points from ``l1b_price_daily`` (KRX-backed wide table).

        Uses SQLite ``rowid`` for provenance (composite PK has no surrogate id).
        Only rows with a non-NULL close are usable; marcap may still be NULL
        (valuation formulas then report missing_market_data). Look-ahead:
        trade_date <= as_of and first_ingested_at <= ingested_through.
        """
        as_of = snapshot.available_as_of.date().isoformat()
        through = _iso(snapshot.ingested_through)
        rows = self._conn.execute(
            "SELECT rowid, security_id, trade_date, close_text, marcap_text,"
            " listed_shares_text"
            " FROM l1b_price_daily"
            " WHERE trade_date <= ?"
            " AND julianday(first_ingested_at) <= julianday(?)"
            " AND close_text IS NOT NULL"
            " ORDER BY security_id, trade_date",
            (as_of, through),
        ).fetchall()
        points: dict[SecurityId, list[MarketPoint]] = {}
        ids_by_date: dict[SecurityId, dict[date, list[int]]] = {}
        for rowid, security_id, trade_date, close, marcap, shares in rows:
            day = date.fromisoformat(trade_date)
            points.setdefault(SecurityId(security_id), []).append(
                MarketPoint(
                    security_id=SecurityId(security_id),
                    trade_date=day,
                    close=Decimal(close),
                    market_cap=Decimal(marcap) if marcap is not None else None,
                    listed_shares=Decimal(shares) if shares is not None else None,
                    currency="KRW",
                )
            )
            ids_by_date.setdefault(SecurityId(security_id), {}).setdefault(day, []).append(
                int(rowid)
            )
        market = {
            sec: {day: tuple(ids) for day, ids in dates.items()}
            for sec, dates in ids_by_date.items()
        }
        return ({sec: tuple(p) for sec, p in points.items()}, market)
