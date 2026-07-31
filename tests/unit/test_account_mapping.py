"""Account mapping layer tests: standard ids, aliases, explicit unresolved, sectors."""

from datetime import date
from decimal import Decimal

import pytest

from mystock.compute.account_mapping import (
    ACCOUNT_MAP_VERSION,
    CANONICAL_METRICS,
    AccountResolver,
)
from mystock.domain import CorporationId, FinancialFact
from mystock.reference.sectors import classify_sector


def make_fact(
    *,
    statement_kind: str = "BS",
    source_account_id: str | None = None,
    account_name: str = "",
    receipt_no: str = "20240101000001",
    period_role: str = "current",
    period_end: date = date(2023, 12, 31),
    amount: Decimal = Decimal("100"),
) -> FinancialFact:
    return FinancialFact(
        corporation_id=CorporationId(1),
        receipt_no=receipt_no,
        report_code="11011",
        business_year=2023,
        statement_scope="CFS",
        statement_kind=statement_kind,
        source_account_id=source_account_id,
        account_name=account_name,
        account_detail=None,
        value_semantics="instant" if statement_kind == "BS" else "annual",
        period_role=period_role,
        period_start=None if statement_kind == "BS" else date(2023, 1, 1),
        period_end=period_end,
        amount=amount,
        currency="KRW",
        unit_multiplier=1,
        source_value_text="100",
    )


def test_account_map_version_exposed() -> None:
    assert ACCOUNT_MAP_VERSION == "1"
    assert AccountResolver.version == "1"
    assert "total_assets" in CANONICAL_METRICS
    assert "shares_outstanding" in CANONICAL_METRICS


def test_standard_id_match_takes_priority() -> None:
    resolver = AccountResolver()
    # account_nm is an unrecognized spelling; the standard id must still win.
    fact = make_fact(source_account_id="ifrs-full_Assets", account_name="총자산")
    (resolution,) = resolver.resolve([fact])
    assert resolution.status == "resolved"
    assert resolution.metric == "total_assets"
    assert resolution.matched_by == "standard_id"
    assert resolution.reason_code is None


def test_standard_id_respects_statement_kind() -> None:
    resolver = AccountResolver()
    # ifrs-full_ProfitLoss means net_income on IS, but is unmapped on BS.
    is_fact = make_fact(
        statement_kind="IS", source_account_id="ifrs-full_ProfitLoss", account_name=""
    )
    bs_fact = make_fact(statement_kind="BS", source_account_id="ifrs-full_ProfitLoss")
    resolutions = resolver.resolve([is_fact, bs_fact])
    assert resolutions[0].status == "resolved"
    assert resolutions[0].metric == "net_income"
    assert resolutions[1].status == "unresolved"
    assert resolutions[1].reason_code == "no_matching_account"


def test_alias_match_when_no_standard_id() -> None:
    resolver = AccountResolver()
    for spelling in ("자산총계", "자산 총계"):
        fact = make_fact(source_account_id=None, account_name=spelling)
        (resolution,) = resolver.resolve([fact])
        assert resolution.status == "resolved"
        assert resolution.metric == "total_assets"
        assert resolution.matched_by == "alias"


def test_alias_is_exact_no_fuzzy() -> None:
    resolver = AccountResolver()
    # Unknown spelling variant must NOT be guessed at.
    fact = make_fact(source_account_id=None, account_name="자  산총계")
    (resolution,) = resolver.resolve([fact])
    assert resolution.status == "unresolved"
    assert resolution.reason_code == "no_matching_account"


def test_unmatched_account_is_explicitly_unresolved() -> None:
    resolver = AccountResolver()
    fact = make_fact(source_account_id=None, account_name="기타포괄손익누계액")
    (resolution,) = resolver.resolve([fact])
    assert resolution.status == "unresolved"
    assert resolution.metric is None
    assert resolution.reason_code == "no_matching_account"


def test_missing_identifiers_is_explicitly_unresolved() -> None:
    resolver = AccountResolver()
    fact = make_fact(source_account_id=None, account_name="")
    (resolution,) = resolver.resolve([fact])
    assert resolution.status == "unresolved"
    assert resolution.reason_code == "missing_account_identifiers"


def test_whitespace_only_name_treated_as_missing() -> None:
    resolver = AccountResolver()
    fact = make_fact(source_account_id="  ", account_name="   ")
    (resolution,) = resolver.resolve([fact])
    assert resolution.status == "unresolved"
    assert resolution.reason_code == "missing_account_identifiers"


def test_duplicate_candidates_never_picks_first_row() -> None:
    resolver = AccountResolver()
    # Two different rows both claim BS assets for the same period/context.
    first = make_fact(
        source_account_id="ifrs-full_Assets", account_name="자산총계", amount=Decimal("100")
    )
    second = make_fact(source_account_id=None, account_name="자산 총계", amount=Decimal("200"))
    resolutions = resolver.resolve([first, second])
    assert all(r.status == "unresolved" for r in resolutions)
    assert all(r.reason_code == "duplicate_candidates" for r in resolutions)
    assert resolver.resolve_metrics([first, second]) == {}


def test_current_and_comparative_periods_are_distinct_contexts() -> None:
    resolver = AccountResolver()
    current = make_fact(source_account_id="ifrs-full_Assets", period_role="current")
    comparative = make_fact(
        source_account_id="ifrs-full_Assets",
        period_role="comparative",
        period_end=date(2022, 12, 31),
        amount=Decimal("90"),
    )
    resolutions = resolver.resolve([current, comparative])
    assert all(r.status == "resolved" for r in resolutions)
    assert all(r.metric == "total_assets" for r in resolutions)


def test_duplicate_alias_entry_rejected_at_construction() -> None:
    with pytest.raises(ValueError, match="duplicate alias entry"):
        AccountResolver(
            alias_entries=(
                ("BS", "자산총계", "total_assets"),
                ("BS", "자산총계", "total_equity"),
            )
        )


def test_duplicate_standard_id_entry_rejected_at_construction() -> None:
    with pytest.raises(ValueError, match="duplicate standard id entry"):
        AccountResolver(
            standard_id_entries=(
                ("BS", "ifrs-full_Assets", "total_assets"),
                ("BS", "ifrs-full_Assets", "total_assets"),
            )
        )


@pytest.mark.parametrize("code", ["64", "641", "64110", "65", "65120", "66", "66199"])
def test_ksic_64_to_66_is_financial(code: str) -> None:
    assert classify_sector(code) == "financial"


@pytest.mark.parametrize("code", [None, "", "  ", "26", "26411", "62", "6", "99999"])
def test_other_codes_are_non_financial(code: str | None) -> None:
    assert classify_sector(code) == "non_financial"
