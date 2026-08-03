from datetime import date

from mystock.domain.periodic_report_identity import (
    FiscalReport,
    ResolvedFiscalPeriod,
    correction_kind,
    normalize_report_name,
    parse_report_suffix,
    resolve_fiscal_periods,
)


def _report(receipt: str, code: str, name: str, year: str = "ignored") -> FiscalReport:
    return FiscalReport(year, receipt, code, name)


def test_suffix_parser_normalizes_stacked_corrections() -> None:
    canonical, corrected = normalize_report_name(
        "[기재정정] [첨부정정] 사업보고서 (2025.03)"
    )
    suffix = parse_report_suffix(canonical)
    assert canonical == "사업보고서(2025.03)"
    assert corrected is True
    assert correction_kind("[기재정정] 사업보고서 (2025.03)") == "기재정정"
    assert suffix is not None
    assert (suffix.suffix_year, suffix.suffix_month) == ("2025", "03")


def test_resolver_uses_suffix_dates_and_report_code_across_calendar_year() -> None:
    reports = (
        _report("annual", "11011", "사업보고서 (2026.03)", "1900"),
        _report("q1", "11013", "분기보고서 (2025.06)", "2099"),
        _report("q3", "11014", "분기보고서 (2025.12)", "bad"),
    )
    periods = resolve_fiscal_periods(reports)
    assert periods == (
        ResolvedFiscalPeriod(
            reports[1], date(2025, 6, 30), date(2025, 4, 1), 3,
            2026, 1, date(2026, 3, 31), False, "annual_report", "annual", None,
        ),
        ResolvedFiscalPeriod(
            reports[2], date(2025, 12, 31), date(2025, 4, 1), 9,
            2026, 3, date(2026, 3, 31), False, "annual_report", "annual", None,
        ),
        ResolvedFiscalPeriod(
            reports[0], date(2026, 3, 31), date(2025, 4, 1), 12,
            2026, 4, date(2026, 3, 31), False, "annual_report", "annual", None,
        ),
    )


def test_resolver_marks_short_fiscal_year_as_transition() -> None:
    reports = (
        _report("a24", "11011", "사업보고서 (2024.12)"),
        _report("a25", "11011", "사업보고서 (2025.06)"),
    )
    periods = resolve_fiscal_periods(reports)
    assert isinstance(periods[1], ResolvedFiscalPeriod)
    assert periods[1].period_start == date(2025, 1, 1)
    assert periods[1].period_months == 6
    assert periods[1].is_transition_period is True


def test_corrected_annual_duplicate_is_one_classification() -> None:
    reports = (
        _report("20250301000001", "11011", "사업보고서 (2024.12)"),
        _report("20250302000002", "11011", "[기재정정] 사업보고서 (2024.12)"),
    )
    periods = resolve_fiscal_periods(reports)
    assert len(periods) == 1
    assert isinstance(periods[0], ResolvedFiscalPeriod)
    assert periods[0].report.rcept_no == "20250302000002"
    assert periods[0].classification_rcept_no == "20250302000002"
