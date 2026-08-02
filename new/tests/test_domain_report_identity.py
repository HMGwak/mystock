import pytest

from mystock.domain.periodic_report_identity import (
    INVALID_FISCAL_MONTH,
    PERIOD_MONTH_CONFLICT,
    QUARTER_MONTH_CONFLICT,
    UNMAPPED_SUFFIX,
    IdentityConflict,
    ReportIdentity,
    correction_kind,
    normalize_report_name,
    resolve_identity,
)


@pytest.mark.parametrize("fiscal_month", range(1, 13))
@pytest.mark.parametrize(
    ("report_kind", "suffix_offset", "expected_code"),
    [
        ("사업보고서", 0, "11011"),
        ("반기보고서", 6, "11012"),
        ("분기보고서", 3, "11013"),
        ("분기보고서", 9, "11014"),
    ],
)
def test_all_fiscal_months_and_periodic_report_kinds(
    fiscal_month: int, report_kind: str, suffix_offset: int, expected_code: str
) -> None:
    suffix_month = ((fiscal_month - 1 + suffix_offset) % 12) + 1
    result = resolve_identity(
        report_nm=f"{report_kind} (2025.{suffix_month:02d})",
        fiscal_month=fiscal_month,
    )
    assert result == ReportIdentity(
        bsns_year="2025",
        reprt_code=expected_code,
        report_kind=report_kind,
        suffix_year="2025",
        suffix_month=f"{suffix_month:02d}",
    )


@pytest.mark.parametrize(
    ("report_nm", "fiscal_month", "expected_code"),
    [
        # 만호제강 (00120872), actual fiscal month 6.
        ("사업보고서 (2025.06)", 6, "11011"),
        # 메이슨캐피탈 (00136101), actual fiscal month 3.
        ("사업보고서 (2026.03)", 3, "11011"),
        ("분기보고서 (2025.09)", 6, "11013"),
        ("분기보고서 (2026.03)", 6, "11014"),
        ("분기보고서 (2025.09)", 12, "11014"),
    ],
)
def test_verified_non_december_examples(
    report_nm: str, fiscal_month: int, expected_code: str
) -> None:
    result = resolve_identity(report_nm=report_nm, fiscal_month=fiscal_month)
    assert isinstance(result, ReportIdentity)
    assert result.reprt_code == expected_code


def test_correction_prefixes_are_normalized_and_classified() -> None:
    canonical, had_prefix = normalize_report_name("[기재정정] 사업보고서 (2024.12)")
    assert canonical == "사업보고서(2024.12)"
    assert had_prefix is True
    assert correction_kind("[기재정정] 사업보고서 (2024.12)") == "기재정정"
    assert correction_kind("[첨부정정][기재정정] 사업보고서 (2024.12)") == "첨부정정"
    result = resolve_identity(
        report_nm="[기재정정] 사업보고서 (2024.12)", fiscal_month=12
    )
    assert isinstance(result, ReportIdentity)
    assert result.reprt_code == "11011"


def test_double_correction_has_same_canonical_name() -> None:
    one, _ = normalize_report_name("[기재정정] 사업보고서 (2024.12)")
    two, _ = normalize_report_name("[기재정정][첨부정정] 사업보고서 (2024.12)")
    assert one == two


def test_unmapped_suffix_is_an_explicit_conflict() -> None:
    result = resolve_identity(report_nm="주요사항보고서 (2025.12)", fiscal_month=12)
    assert result == IdentityConflict(
        reason_code=UNMAPPED_SUFFIX,
        detail="report name does not match a periodic report suffix: '주요사항보고서 (2025.12)'",
    )


@pytest.mark.parametrize("fiscal_month", [0, 13, True, "12"])
def test_invalid_fiscal_month_is_an_explicit_conflict(fiscal_month: object) -> None:
    result = resolve_identity(
        report_nm="사업보고서 (2025.12)", fiscal_month=fiscal_month  # type: ignore[arg-type]
    )
    assert isinstance(result, IdentityConflict)
    assert result.reason_code == INVALID_FISCAL_MONTH


def test_quarter_month_conflict_is_not_silently_corrected() -> None:
    result = resolve_identity(report_nm="분기보고서 (2025.05)", fiscal_month=12)
    assert isinstance(result, IdentityConflict)
    assert result.reason_code == QUARTER_MONTH_CONFLICT


@pytest.mark.parametrize(
    "report_nm",
    ["사업보고서 (2025.12)", "반기보고서 (2025.06)"],
)
def test_non_quarter_month_conflict_is_explicit(report_nm: str) -> None:
    result = resolve_identity(report_nm=report_nm, fiscal_month=6)
    assert isinstance(result, IdentityConflict)
    assert result.reason_code == PERIOD_MONTH_CONFLICT


def test_manho_steel_wrong_acc_mt_is_rejected_at_business_report_boundary() -> None:
    result = resolve_identity(report_nm="사업보고서 (2025.06)", fiscal_month=12)
    assert isinstance(result, IdentityConflict)
    assert result.reason_code == PERIOD_MONTH_CONFLICT


@pytest.mark.parametrize(
    "report_nm",
    [
        "사업보고서 (2024.13)",
        "사업보고서 (2024.00)",
        "반기보고서 (2025.99)",
        "사업보고서 (2024.12)extra",
    ],
)
def test_invalid_or_trailing_period_suffix_is_unmapped(report_nm: str) -> None:
    result = resolve_identity(report_nm=report_nm, fiscal_month=12)
    assert isinstance(result, IdentityConflict)
    assert result.reason_code == UNMAPPED_SUFFIX
