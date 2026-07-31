"""Unit coverage for fnlttSinglAcntAll normalization.

The fixtures are local JSON files; these tests never contact OpenDART.
"""

import json
from pathlib import Path

import pytest

from mystock.db.ingestion.dart.normalize import (
    FinancialNormalizeError,
    normalize_fnltt_singl_acnt_all,
)

FIXTURES = Path(__file__).parents[1] / "fixtures" / "dart"
ANNUAL = FIXTURES / "dart_fnltt_annual_11011.json"
INTERIM = FIXTURES / "dart_fnltt_interim_11013.json"


def _normalize(path: Path):
    report = normalize_fnltt_singl_acnt_all(
        path.read_bytes(), expected_corp_code="00126380"
    )
    assert report is not None
    return report


def test_annual_fixture_preserves_all_cells_and_parses_values() -> None:
    report = _normalize(ANNUAL)

    assert report.receipt_no == "20260407001234"
    assert report.business_year == "2025"
    assert report.report_code == "11011"
    # Every fixture row exposes five amount columns. Empty cells are facts too.
    assert len(report.periods) == 15
    assert len(report.values) == 45

    assets = next(
        value
        for value in report.values
        if value.account_name == "자산총계" and value.source_column == "thstrm_amount"
    )
    assert assets.source_value_text == "443,600,000"
    assert assets.amount_text == "443600000"
    assert assets.currency == "천원"
    assert assets.unit_multiplier == 1_000

    custom = next(
        value
        for value in report.values
        if value.account_name == "기타포괄손익누계액"
        and value.source_column == "thstrm_amount"
    )
    assert custom.source_account_id is None
    assert custom.account_detail == "기타"


def test_empty_amount_is_preserved_as_null() -> None:
    report = _normalize(ANNUAL)

    empty = next(
        value
        for value in report.values
        if value.account_name == "자본총계"
        and value.source_column == "bfefrmtrm_amount"
    )
    assert empty.source_value_text == ""
    assert empty.amount_text is None


def test_interim_and_comparative_periods_are_classified_without_derivation() -> None:
    report = _normalize(INTERIM)
    periods = {
        (period.statement_kind, period.source_column): period for period in report.periods
    }

    assert len(report.values) == 15
    assert periods[("BS", "thstrm_amount")].value_semantics == "instant"
    assert periods[("BS", "frmtrm_amount")].period_role == "comparative"
    assert periods[("BS", "frmtrm_amount")].value_semantics == "instant"
    assert periods[("IS", "thstrm_amount")].value_semantics == "quarter"
    assert periods[("IS", "thstrm_add_amount")].value_semantics == "ytd"
    assert periods[("IS", "frmtrm_amount")].period_role == "comparative"
    assert periods[("IS", "frmtrm_amount")].value_semantics == "quarter"
    assert periods[("IS", "frmtrm_add_amount")].period_role == "comparative"
    assert periods[("IS", "frmtrm_add_amount")].value_semantics == "ytd"
    # No Q4 or TTM synthetic columns are introduced in v1.
    assert {period.source_column for period in report.periods} <= {
        "thstrm_amount",
        "thstrm_add_amount",
        "frmtrm_amount",
        "frmtrm_add_amount",
        "bfefrmtrm_amount",
    }


def test_parse_failures_duplicates_and_mixed_currency_are_collected() -> None:
    payload = json.loads(INTERIM.read_text(encoding="utf-8"))
    first, second, third = payload["list"]
    first["thstrm_amount"] = "not-a-number"
    first["currency"] = "백만원"
    second["currency"] = "천원"
    third["account_id"] = second["account_id"]
    third["account_nm"] = second["account_nm"]
    third["account_detail"] = second["account_detail"]

    report = normalize_fnltt_singl_acnt_all(
        json.dumps(payload, ensure_ascii=False).encode(),
        expected_corp_code="00126380",
    )
    assert report is not None

    malformed = next(
        value
        for value in report.values
        if value.account_name == "자산총계" and value.source_column == "thstrm_amount"
    )
    assert malformed.source_value_text == "not-a-number"
    assert malformed.amount_text is None
    assert malformed.unit_multiplier == 1_000_000
    revenue = next(
        value
        for value in report.values
        if value.account_name == "매출액" and value.source_column == "thstrm_amount"
    )
    assert revenue.unit_multiplier == 1_000
    assert any(error.startswith("unparseable_amount:") for error in report.errors)
    assert any(error.startswith("duplicate_account:") for error in report.errors)


@pytest.mark.parametrize(
    "payload, message",
    [
        ({"status": "000"}, "no 'list' key"),
        ({"status": "000", "list": {}}, "not an array"),
    ],
)
def test_malformed_envelopes_raise_explicit_error(
    payload: dict[str, object], message: str
) -> None:
    with pytest.raises(FinancialNormalizeError, match=message):
        normalize_fnltt_singl_acnt_all(json.dumps(payload).encode())
