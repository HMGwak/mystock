"""KSIC financial-sector classification: single source of truth.

KSIC divisions 64 (금융업), 65 (보험 및 연금업), 66 (금융·보험 보조업) classify as
``financial``; everything else (including missing/blank industry_code) is
``non_financial``. Both consumers - the account/indicator layer
(:mod:`mystock.indicators.accounts`, which needs the ``Sector`` label to gate
not_applicable indicators) and the universe layer
(:mod:`mystock.screening.universe`, which needs a plain bool to exclude
financial corporations from the default universe) - share this one map.
"""

from __future__ import annotations

from typing import Final, Literal

# KSIC divisions 64 (금융업), 65 (보험 및 연금업), 66 (금융·보험 보조업).
FINANCIAL_KSIC_DIVISIONS: Final = frozenset({"64", "65", "66"})

Sector = Literal["financial", "non_financial"]


def classify_sector(industry_code: str | None) -> Sector:
    """KSIC industry_code -> sector. Divisions 64-66 are financial."""
    if not industry_code:
        return "non_financial"
    code = industry_code.strip()
    return "financial" if code[:2] in FINANCIAL_KSIC_DIVISIONS else "non_financial"


def is_financial(industry_code: str | None) -> bool:
    """KSIC division (first two digits) in 64-66 -> financial corporation."""
    return classify_sector(industry_code) == "financial"
