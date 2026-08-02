"""Pure report-name normalization and fiscal-period identity resolution."""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date
from typing import Literal

from mystock.domain.period import period_end

UNMAPPED_SUFFIX = "UNMAPPED_SUFFIX"
PERIOD_MONTH_CONFLICT = "PERIOD_MONTH_CONFLICT"
QUARTER_MONTH_CONFLICT = "QUARTER_MONTH_CONFLICT"
INVALID_FISCAL_MONTH = "INVALID_FISCAL_MONTH"

AMENDMENT_PREFIXES = ("기재정정", "첨부정정", "첨부추가", "정정명령부과")
_AMENDMENT_PREFIX_RE = re.compile(r"^\[(" + "|".join(AMENDMENT_PREFIXES) + r")\]\s*")
_PERIODIC_REPORT_RE = re.compile(
    r"(사업보고서|반기보고서|분기보고서)\((\d{4})\.((?:0[1-9])|(?:1[0-2]))\)"
)


@dataclass(frozen=True, slots=True)
class FiscalReport:
    """One report-grain observation needed by fiscal identity resolution."""

    dart_bsns_year: str
    rcept_no: str
    reprt_code: str
    report_nm: str


@dataclass(frozen=True, slots=True)
class ResolvedFiscalPeriod:
    """A report identity proven from annual suffix-date evidence."""

    report: FiscalReport
    period_end: date
    period_start: date
    period_months: int
    fiscal_year: int
    fiscal_quarter: int
    fiscal_year_end: date
    is_transition_period: bool
    source: Literal["annual_report", "carried_forward"]
    classification_rcept_no: str | None
    prior_proven_fye: date | None


@dataclass(frozen=True, slots=True)
class UnresolvedFiscalPeriod:
    """A parsed report whose fiscal identity cannot be proven."""

    report: FiscalReport
    period_end: date
    unresolved_reason: Literal[
        "no_annual_evidence", "prior_fye_gap", "conflicting_evidence"
    ]


FiscalPeriodResolution = ResolvedFiscalPeriod | UnresolvedFiscalPeriod


@dataclass(frozen=True)
class ReportIdentity:
    """The normalized identity of one periodic report."""

    bsns_year: str
    reprt_code: str
    report_kind: str
    suffix_year: str
    suffix_month: str


@dataclass(frozen=True)
class ReportSuffix:
    """The kind and calendar suffix parsed from one periodic report name."""

    report_kind: str
    suffix_year: str
    suffix_month: str


@dataclass(frozen=True)
class IdentityConflict:
    """A report identity that cannot be proven from its name and fiscal month."""

    reason_code: str
    detail: str


def normalize_report_name(report_nm: str) -> tuple[str, bool]:
    """Strip stacked amendment prefixes and whitespace from a report name."""
    name = report_nm.strip()
    had_prefix = False
    while True:
        match = _AMENDMENT_PREFIX_RE.match(name)
        if match is None:
            break
        had_prefix = True
        name = name[match.end() :].strip()
    return "".join(name.split()), had_prefix


def correction_kind(report_nm: str) -> str | None:
    """Return the first recognized amendment prefix, if present."""
    match = _AMENDMENT_PREFIX_RE.match(report_nm.strip())
    return match.group(1) if match is not None else None


def parse_report_suffix(report_nm: str) -> ReportSuffix | None:
    """Parse a normalized periodic-report suffix without inferring its code."""
    canonical, _ = normalize_report_name(report_nm)
    match = _PERIODIC_REPORT_RE.fullmatch(canonical)
    if match is None:
        return None
    report_kind, suffix_year, suffix_month = match.groups()
    return ReportSuffix(report_kind, suffix_year, suffix_month)


def _conflict(reason_code: str, detail: str) -> IdentityConflict:
    return IdentityConflict(reason_code=reason_code, detail=detail)


def _month_end(year: int, month: int) -> date:
    return date(year, month, calendar.monthrange(year, month)[1])


def _add_months(value: date, months: int) -> date:
    absolute = value.year * 12 + value.month - 1 + months
    year, month0 = divmod(absolute, 12)
    return _month_end(year, month0 + 1)


def _month_distance(start: date, end: date) -> int:
    return (end.year - start.year) * 12 + end.month - start.month


def _report_end(report: FiscalReport) -> date | None:
    suffix = parse_report_suffix(report.report_nm)
    if suffix is None:
        return None
    return _month_end(int(suffix.suffix_year), int(suffix.suffix_month))


def resolve_fiscal_periods(
    reports: tuple[FiscalReport, ...],
) -> tuple[FiscalPeriodResolution, ...]:
    """Resolve one corporation's reports solely from suffix dates and codes."""
    parsed = [(report, end) for report in reports if (end := _report_end(report)) is not None]
    canonical: dict[tuple[date, str], FiscalReport] = {}
    for report, end in parsed:
        key = (end, report.reprt_code)
        current = canonical.get(key)
        if current is None or report.rcept_no > current.rcept_no:
            canonical[key] = report

    annual_by_end: dict[date, FiscalReport] = {}
    for (end, code), report in canonical.items():
        suffix = parse_report_suffix(report.report_nm)
        if code == "11011" and suffix is not None and suffix.report_kind == "사업보고서":
            annual_by_end[end] = report
    proven = tuple(sorted(annual_by_end))
    quarters = {"11013": 1, "11012": 2, "11014": 3, "11011": 4}
    resolutions: list[FiscalPeriodResolution] = []

    for (end, code), report in sorted(canonical.items()):
        quarter = quarters.get(code)
        direct = [fye for fye in proven if _add_months(fye, -12) < end <= fye]
        source: Literal["annual_report", "carried_forward"]
        classification_receipt: str | None
        prior_evidence: date | None
        if direct:
            fiscal_end = direct[0]
            source = "annual_report"
            classification_receipt = annual_by_end[fiscal_end].rcept_no
            prior_evidence = None
            previous = max((fye for fye in proven if fye < fiscal_end), default=None)
            baseline = previous if previous is not None else _add_months(fiscal_end, -12)
            transition = previous is not None and _month_distance(previous, fiscal_end) != 12
        else:
            previous = max((fye for fye in proven if fye < end), default=None)
            if previous is None:
                resolutions.append(UnresolvedFiscalPeriod(report, end, "no_annual_evidence"))
                continue
            fiscal_end = _add_months(previous, 12)
            if end > fiscal_end:
                resolutions.append(UnresolvedFiscalPeriod(report, end, "prior_fye_gap"))
                continue
            source = "carried_forward"
            classification_receipt = None
            prior_evidence = previous
            baseline = previous
            transition = False

        months = _month_distance(baseline, end)
        if quarter is None or (not transition and months != 3 * quarter):
            resolutions.append(UnresolvedFiscalPeriod(report, end, "conflicting_evidence"))
            continue
        resolutions.append(
            ResolvedFiscalPeriod(
                report=report,
                period_end=end,
                period_start=_add_months(baseline, 1).replace(day=1),
                period_months=months,
                fiscal_year=fiscal_end.year,
                fiscal_quarter=quarter,
                fiscal_year_end=fiscal_end,
                is_transition_period=transition,
                source=source,
                classification_rcept_no=classification_receipt,
                prior_proven_fye=prior_evidence,
            )
        )
    return tuple(resolutions)


def resolve_identity(
    *,
    report_nm: str,
    fiscal_month: int,
) -> ReportIdentity | IdentityConflict:
    """Resolve a periodic report to its DART report code without guessing.

    ``fiscal_month`` must be the *proven* fiscal year-end month.  Do not pass
    ``dart_company.acc_mt`` through unchanged: some companies have an
    incorrect ``acc_mt`` (including Manho Steel), and the wrong month can
    silently swap a 1Q and 3Q report.  The proven month is derived in stage A
    from that company's business-report suffix.
    """
    if (
        not isinstance(fiscal_month, int)
        or isinstance(fiscal_month, bool)
        or not 1 <= fiscal_month <= 12
    ):
        return _conflict(
            INVALID_FISCAL_MONTH,
            f"fiscal_month must be an integer in 1..12: {fiscal_month!r}",
        )

    parsed = parse_report_suffix(report_nm)
    if parsed is None:
        return _conflict(
            UNMAPPED_SUFFIX,
            f"report name does not match a periodic report suffix: {report_nm!r}",
        )

    report_kind = parsed.report_kind
    suffix_year = parsed.suffix_year
    suffix_month = parsed.suffix_month
    suffix_value = int(suffix_month)
    if report_kind == "사업보고서":
        reprt_code = "11011"
    elif report_kind == "반기보고서":
        reprt_code = "11012"
    else:
        for candidate in ("11013", "11014"):
            if period_end(suffix_year, candidate, fiscal_month).month == suffix_value:
                reprt_code = candidate
                break
        else:
            return _conflict(
                QUARTER_MONTH_CONFLICT,
                "quarter report suffix month does not match fiscal month + 3 or + 9: "
                f"suffix_month={suffix_month!r}, fiscal_month={fiscal_month!r}",
            )

    if period_end(suffix_year, reprt_code, fiscal_month).month != suffix_value:
        return _conflict(
            PERIOD_MONTH_CONFLICT,
            f"{report_kind} suffix month does not match fiscal month for "
            f"reprt_code={reprt_code}: suffix_month={suffix_month!r}, "
            f"fiscal_month={fiscal_month!r}",
        )

    return ReportIdentity(
        bsns_year=suffix_year,
        reprt_code=reprt_code,
        report_kind=report_kind,
        suffix_year=suffix_year,
        suffix_month=suffix_month,
    )
