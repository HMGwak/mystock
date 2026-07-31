"""Canonical domain records shared across layers (design-advisory section 6).

Frozen dataclasses (not pydantic models): these are internal records created by
ingestion normalization and consumed by indicators/screening. Amounts are
Decimal, never float; missing values stay None and are never coerced to zero.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from mystock.domain.identifiers import (
    CorporationId,
    ReportCode,
    SecurityId,
    SourceName,
    StatementScope,
    ValueSemantics,
)


@dataclass(frozen=True)
class FinancialFact:
    """One normalized account value from a DART financial statement.

    ``amount`` is canonical: parsed from ``source_value_text`` and scaled by
    ``unit_multiplier`` (DART reports amounts in 원/천원/백만원). The raw text is
    kept for audit; comparatives (전기/전전기 columns) are separate facts with
    ``period_role="comparative"``.
    """

    corporation_id: CorporationId
    receipt_no: str  # filing rcept_no: revision token + provenance
    report_code: ReportCode
    business_year: int
    statement_scope: StatementScope
    statement_kind: str  # sj_div: BS / IS / CIS / CF / SCE
    source_account_id: str | None  # 표준계정코드; None for "-표준계정코드 미사용-"
    account_name: str
    account_detail: str | None
    value_semantics: ValueSemantics
    period_role: str  # "current" (당기) or "comparative" (전기/전전기)
    period_start: date | None  # None for instant (balance sheet) facts
    period_end: date
    amount: Decimal
    currency: str
    unit_multiplier: int
    source_value_text: str | None  # raw text as received (commas/blanks intact)


@dataclass(frozen=True)
class MarketPoint:
    """One end-of-day market observation for a security.

    Snapshot (KRX-MARCAP) rows carry all fields; OHLCV-only rows leave
    ``market_cap``/``listed_shares`` as None.
    """

    security_id: SecurityId
    trade_date: date
    close: Decimal
    market_cap: Decimal | None
    listed_shares: Decimal | None
    currency: str = "KRW"
    source: SourceName = "market"


@dataclass(frozen=True)
class CorporationProfile:
    """Company overview from DART company.json (one row per corporation)."""

    corporation_id: CorporationId
    corp_code: str  # DART 8-char corporation code
    name: str
    corp_class: str | None  # corp_cls: Y=KOSPI, K=KOSDAQ, E=기타, N=비상장
    industry_code: str | None  # induty_code (KSIC); 64-66 = financial sector
    fiscal_month: int | None  # acc_mt (결산월)
