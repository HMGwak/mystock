"""Universe composition rules (plan todo 15).

Owns the concrete universe injected into ScorecardSpec.universe. The default
universe is "listed common shares of non-financial corporations with a live
market quote", built from L1 tables (security / l1b_corporation_profile /
l1b_market_observation) - it never reads L2.

Composition rules, each recording an explicit reason per exclusion:

1. market: only KOSPI / KOSDAQ. Source is the FDR Market column stored on
   security.market; when that is NULL the DART l1b_corporation_profile.corp_class
   is the fallback (Y=유가증권 -> KOSPI, K=코스닥 -> KOSDAQ). Anything else
   (KONEX, 기타, unknown) is excluded.
2. preferred shares excluded via an explicit rule table (classify_preferred):
   - FDR Name ending in a '우' variant ('...우', '...우B', '...우(전환)')
   - FDR Dept column containing '우선주' (not persisted by v1 storage; the
     rule is applied by classify_preferred wherever dept text is available)
   - stock code last char in {5, 7, 9, K, L, M, N} -> suspected preferred
3. securities absent from the latest market snapshot (no l1b_market_observation
   row on the max trade_date) are presumed delisted/suspended -> excluded.
   With an empty snapshot table every security fails this rule.
4. financial corporations (l1b_corporation_profile.industry_code KSIC division
   64-66: 금융업/보험업) are separated out of the default universe.
   PLACEHOLDER: a dedicated 'financial_basic' spec (bank/insurer-specific
   indicators instead of the industrial ratio catalog) is planned; until it
   exists, financials are excluded here rather than screened with
   not_applicable indicators.

A corporation is included iff it is non-financial AND at least one of its
linked securities passes rules 1-3 (the common share). No implicit
exclusions: every dropped corporation carries at least one recorded reason.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

from mystock.domain.identifiers import CorporationId

DEFAULT_UNIVERSE = "default"

LISTED_MARKETS: frozenset[str] = frozenset({"KOSPI", "KOSDAQ"})
# DART corp_cls fallback when the FDR Market column was not stored.
LISTED_CORP_CLASSES: frozenset[str] = frozenset({"Y", "K"})
# KSIC divisions 64-66: 금융 및 보험업 (banking 64, insurance 65, aux 66).
FINANCIAL_KSIC_DIVISIONS: frozenset[str] = frozenset({"64", "65", "66"})
# KRX convention: preferred/convertible-preferred issues carry these suffixes.
PREFERRED_CODE_SUFFIXES: frozenset[str] = frozenset("579KLMN")
# '우' variants at the end of the FDR Name: 삼성전자우, 현대차2우B, 대한항공우(전환).
_PREFERRED_NAME_RE = re.compile(r"우B?(\(전환\))?\s*$")


def classify_preferred(
    name: str | None, dept: str | None, stock_code: str | None
) -> str | None:
    """Explicit preferred-share rule table. Returns the reason or None.

    Rules are checked in table order; the first match is the recorded reason.
    Malformed input (None/empty name or dept, empty code) simply does not
    match that rule - it is never an implicit exclusion.
    """
    if name:
        if _PREFERRED_NAME_RE.search(name.strip()):
            return "preferred_name_pattern"
    if dept and "우선주" in dept:
        return "preferred_dept_label"
    if stock_code:
        code = stock_code.strip()
        if code and code[-1].upper() in PREFERRED_CODE_SUFFIXES:
            return "preferred_code_suffix"
    return None


def is_financial(industry_code: str | None) -> bool:
    """KSIC division (first two digits) in 64-66 -> financial corporation."""
    if not industry_code:
        return False
    code = industry_code.strip()
    return code[:2] in FINANCIAL_KSIC_DIVISIONS


@dataclass(frozen=True)
class UniverseExclusion:
    """One recorded exclusion. stock_code is None for corporation-level rules."""

    corporation_id: CorporationId
    stock_code: str | None
    reason: str
    detail: str


@dataclass(frozen=True)
class Universe:
    """Result of one universe build: included corporations + all exclusions."""

    included: frozenset[CorporationId]
    exclusions: tuple[UniverseExclusion, ...]

    def reasons_for(self, corporation_id: CorporationId) -> tuple[UniverseExclusion, ...]:
        return tuple(e for e in self.exclusions if e.corporation_id == corporation_id)


def build_default_universe(conn: sqlite3.Connection) -> Universe:
    """Compose the default universe from L1 security/profile/snapshot tables."""
    latest_date_row = conn.execute(
        "SELECT MAX(trade_date) FROM l1b_market_observation"
    ).fetchone()
    latest_trade_date: str | None = latest_date_row[0] if latest_date_row else None
    quoted_security_ids: set[int] = set()
    if latest_trade_date is not None:
        quoted_security_ids = {
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT security_id FROM l1b_market_observation WHERE trade_date = ?",
                (latest_trade_date,),
            ).fetchall()
        }

    rows = conn.execute(
        "SELECT c.id, p.corp_class, p.industry_code,"
        " s.id, s.stock_code, s.security_name, s.market"
        " FROM l1b_corporation c"
        " LEFT JOIN l1b_corporation_profile p ON p.corporation_id = c.id"
        " LEFT JOIN l1b_security s ON s.corporation_id = c.id"
        " ORDER BY c.id, s.id"
    ).fetchall()

    per_corp: dict[int, dict] = {}
    for corp_id, corp_class, industry_code, sec_id, stock_code, sec_name, market in rows:
        entry = per_corp.setdefault(
            int(corp_id),
            {
                "corp_class": corp_class,
                "industry_code": industry_code,
                "securities": [],
                "has_common": False,
            },
        )
        if sec_id is None:
            continue
        reason = _security_exclusion_reason(
            corp_class=corp_class,
            market=market,
            name=sec_name,
            stock_code=stock_code,
            quoted=sec_id in quoted_security_ids,
        )
        entry["securities"].append((stock_code, reason))
        if reason is None:
            entry["has_common"] = True

    included: list[int] = []
    exclusions: list[UniverseExclusion] = []
    for corp_id, entry in per_corp.items():
        cid = CorporationId(corp_id)
        reasons: list[UniverseExclusion] = []
        if is_financial(entry["industry_code"]):
            reasons.append(
                UniverseExclusion(
                    cid,
                    None,
                    "financial_sector",
                    f"industry_code={entry['industry_code']} (KSIC 64-66);"
                    " reserved for a future 'financial_basic' spec",
                )
            )
        securities = entry["securities"]
        if not securities:
            reasons.append(
                UniverseExclusion(
                    cid,
                    None,
                    "no_linked_security",
                    "no security row linked to this corporation",
                )
            )
        elif not entry["has_common"]:
            for stock_code, reason in securities:
                assert reason is not None  # has_common False => every security failed
                reasons.append(UniverseExclusion(cid, stock_code, reason[0], reason[1]))

        if reasons:
            exclusions.extend(reasons)
        else:
            included.append(corp_id)

    return Universe(frozenset(included), tuple(exclusions))


def _security_exclusion_reason(
    *,
    corp_class: str | None,
    market: str | None,
    name: str | None,
    stock_code: str | None,
    quoted: bool,
) -> tuple[str, str] | None:
    """Rules 1-3 for one security. None means the security passes."""
    effective_market = market.strip().upper() if market else None
    if effective_market is None and corp_class:
        effective_market = {"Y": "KOSPI", "K": "KOSDAQ"}.get(corp_class.strip().upper())
    if effective_market not in LISTED_MARKETS:
        return (
            "market_not_listed",
            f"market={market or corp_class or 'unknown'} not in {sorted(LISTED_MARKETS)}",
        )
    preferred_reason = classify_preferred(name, None, stock_code)
    if preferred_reason is not None:
        return (
            preferred_reason,
            f"name={name!r} code={stock_code!r} matched preferred-share rule table",
        )
    if not quoted:
        return (
            "absent_from_latest_snapshot",
            "no l1b_market_observation on the latest snapshot date"
            " (presumed delisted/suspended, or snapshot not yet ingested)",
        )
    return None
