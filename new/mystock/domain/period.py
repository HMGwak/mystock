"""Pure fiscal-period calculations used by the L1b financial tables."""

from __future__ import annotations

import calendar
from datetime import date

_OFFSETS = {"11011": 0, "11013": 3, "11012": 6, "11014": 9}


def period_end(bsns_year: str, reprt_code: str, fiscal_month: int) -> date:
    """Return the period end date for a DART report.

    ``bsns_year`` is the calendar year containing the report's period end,
    not necessarily the start year of a non-December fiscal year.
    """
    if reprt_code not in _OFFSETS:
        raise ValueError(f"unknown DART report code: {reprt_code!r}")
    if (
        not isinstance(fiscal_month, int)
        or isinstance(fiscal_month, bool)
        or not 1 <= fiscal_month <= 12
    ):
        raise ValueError(f"fiscal_month must be an integer in 1..12: {fiscal_month!r}")
    try:
        year = int(bsns_year)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid bsns_year: {bsns_year!r}") from exc
    if len(str(bsns_year)) != 4 or year < 1:
        raise ValueError(f"invalid bsns_year: {bsns_year!r}")
    month = ((fiscal_month - 1 + _OFFSETS[reprt_code]) % 12) + 1
    return date(year, month, calendar.monthrange(year, month)[1])


def period_months(sj_div: str, reprt_code: str) -> int | None:
    """Return duration semantics for a statement/report pair.

    Balance sheets are point-in-time (``None``); IS/CIS interim values are
    independent three-month quarters while CF is year-to-date.
    """
    if reprt_code not in _OFFSETS:
        raise ValueError(f"unknown DART report code: {reprt_code!r}")
    if sj_div == "BS":
        return None
    if sj_div in {"IS", "CIS"}:
        return 12 if reprt_code == "11011" else 3
    if sj_div == "CF":
        return {"11013": 3, "11012": 6, "11014": 9, "11011": 12}[reprt_code]
    raise ValueError(f"unknown statement division: {sj_div!r}")


def period_start(end: date, months: int | None) -> date | None:
    """Return the first day of the period ending at ``end``."""
    if months is None:
        return None
    if not isinstance(months, int) or isinstance(months, bool) or months <= 0:
        raise ValueError(f"months must be a positive integer or None: {months!r}")
    zero_based = end.year * 12 + end.month - 1 - (months - 1)
    year, month0 = divmod(zero_based, 12)
    return date(year, month0 + 1, 1)


def annual_period_months(previous_end: date | None, end: date) -> int:
    """Return the month length of an annual period from two fiscal ends.

    A missing predecessor means the normal twelve-month duration.  When both
    ends are known, the calendar-month distance preserves short or long
    transition years caused by a fiscal-year-end change.  The caller is
    responsible for passing a *consecutive* prior fiscal year; a missing
    intermediate year must not be treated as a long accounting period.
    """
    if previous_end is None:
        return 12
    if end <= previous_end:
        raise ValueError(
            f"annual period end must follow its predecessor: {previous_end!r}, {end!r}"
        )
    months = (end.year - previous_end.year) * 12 + end.month - previous_end.month
    if months <= 0:
        raise ValueError(f"annual period has no positive month length: {previous_end!r}, {end!r}")
    return months
