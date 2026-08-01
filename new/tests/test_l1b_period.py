"""Exhaustive fiscal-month/report-code coverage for L1b period math."""

from calendar import monthrange
from datetime import date

import pytest

from mystock.db.derive.period import period_end, period_months, period_start


@pytest.mark.parametrize("fiscal_month", range(1, 13))
@pytest.mark.parametrize(
    "reprt_code,offset", [("11011", 0), ("11013", 3), ("11012", 6), ("11014", 9)]
)
def test_all_48_period_end_combinations(fiscal_month: int, reprt_code: str, offset: int) -> None:
    month = ((fiscal_month - 1 + offset) % 12) + 1
    expected = date(2025, month, monthrange(2025, month)[1])
    assert period_end("2025", reprt_code, fiscal_month) == expected


@pytest.mark.parametrize("code,months", [("11013", 3), ("11012", 3), ("11014", 3), ("11011", 12)])
def test_is_period_months(code: str, months: int) -> None:
    assert period_months("IS", code) == months
    assert period_months("CIS", code) == months


@pytest.mark.parametrize("code,months", [("11013", 3), ("11012", 6), ("11014", 9), ("11011", 12)])
def test_cf_period_months(code: str, months: int) -> None:
    assert period_months("CF", code) == months


def test_balance_sheet_is_point_in_time() -> None:
    end = date(2025, 6, 30)
    assert period_months("BS", "11012") is None
    assert period_start(end, None) is None


def test_unknown_values_raise() -> None:
    with pytest.raises(ValueError):
        period_end("2025", "99999", 12)
    with pytest.raises(ValueError):
        period_months("SCE", "11011")
