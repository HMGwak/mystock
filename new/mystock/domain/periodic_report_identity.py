"""Pure report-name normalization and fiscal-period identity resolution."""

from __future__ import annotations

import re
from dataclasses import dataclass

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
