from mystock.db.derive.filing import _classify


def test_all_correction_kinds_are_classified() -> None:
    for kind in ("기재정정", "첨부정정", "첨부추가", "정정명령부과"):
        result = _classify(f"[{kind}] 사업보고서 (2025.12)", 12)
        assert result == ("2025", "11011", 1, kind)


def test_unsupported_periodic_month_is_excluded() -> None:
    assert _classify("분기보고서 (2025.06)", 12) is None
