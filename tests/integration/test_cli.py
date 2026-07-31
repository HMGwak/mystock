"""Integration tests for the CLI (plan todo 16).

tmp DB (real migrations, tmp DATA_ROOT) + fake external services via
monkeypatch: no network, no real DART/FDR calls.
"""

from __future__ import annotations

import csv
from types import SimpleNamespace

import pytest

from mystock.config import Settings
from mystock.presentation import cli


def run_cli(argv: list[str]) -> int:
    """Invoke cli.main, folding argparse SystemExit into an exit code."""
    try:
        return cli.main(argv)
    except SystemExit as exc:  # argparse --help / usage errors
        return exc.code if isinstance(exc.code, int) else 1


@pytest.fixture
def test_settings(tmp_path, monkeypatch) -> Settings:
    """Point the CLI at a tmp DATA_ROOT with a dummy API key."""
    settings = Settings(dart_api_key="test-key", data_root=tmp_path / "data")
    monkeypatch.setattr(cli, "Settings", lambda: settings)
    return settings


class _FakeDartClient:
    """Context-manager stand-in for DartClient (never touches the network)."""

    def __init__(self, *_args, **_kwargs) -> None:
        pass

    def __enter__(self) -> _FakeDartClient:
        return self

    def __exit__(self, *_exc: object) -> None:
        pass


@pytest.fixture
def fake_dart_client(monkeypatch):
    monkeypatch.setattr(
        cli.DartClient, "from_settings", classmethod(lambda cls, settings: _FakeDartClient())
    )
    monkeypatch.setattr(cli, "RawFileStore", lambda conn, data_root=None: SimpleNamespace())


# ---------------------------------------------------------------- help/usage


HELP_ARGV = [
    ["--help"],
    ["ingest", "--help"],
    ["ingest", "corplist", "--help"],
    ["ingest", "dart", "--help"],
    ["ingest", "market", "--help"],
    ["update", "--help"],
    ["compute", "--help"],
    ["screen", "--help"],
    ["status", "--help"],
]


@pytest.mark.parametrize("argv", HELP_ARGV, ids=[" ".join(a) for a in HELP_ARGV])
def test_help_exits_zero(argv: list[str]) -> None:
    assert run_cli(argv) == 0


def test_unknown_subcommand_exit_2() -> None:
    assert run_cli(["frobnicate"]) == 2


def test_missing_subcommand_exit_2() -> None:
    assert run_cli([]) == 2


def test_bad_years_format_exit_2() -> None:
    assert run_cli(["ingest", "dart", "--years", "2015/2020"]) == 2
    assert run_cli(["ingest", "dart", "--years", "abcd-efgh"]) == 2
    assert run_cli(["ingest", "dart", "--years", "2024-2015"]) == 2


def test_top_zero_exit_2() -> None:
    assert run_cli(["screen", "--top", "0"]) == 2


# --------------------------------------------------------------------- screen


def _result_rows() -> list[cli.ScreenResultRow]:
    return [
        cli.ScreenResultRow(rank=1, stock_code="005930", corp_name="삼성전자", score_text="0.85"),
        cli.ScreenResultRow(rank=2, stock_code="000660", corp_name="SK하이닉스", score_text="0.65"),
    ]


def test_screen_export_csv(
    test_settings, fake_dart_client, tmp_path, monkeypatch, capsys
) -> None:
    monkeypatch.setattr(cli, "run_screen", lambda conn, spec: 7)
    monkeypatch.setattr(
        cli, "load_screen_results", lambda conn, run_id, *, top=None: _result_rows()[: top or 20]
    )
    export = tmp_path / "out" / "screen.csv"
    assert run_cli(["screen", "--top", "2", "--export", str(export)]) == 0
    with export.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.reader(fh))
    assert rows[0] == list(cli.CSV_HEADER)
    assert rows[1] == ["1", "005930", "삼성전자", "0.85"]
    assert len(rows) == 3
    assert "exported 2 rows" in capsys.readouterr().out


def test_screen_before_compute_exit_2(test_settings, capsys) -> None:
    """Real run_screen against an empty tmp DB: no l2_compute_run -> exit 2."""
    assert run_cli(["screen"]) == 2
    assert "l2_compute_run 없음" in capsys.readouterr().err


def test_screen_unknown_spec_exit_2(test_settings, capsys) -> None:
    assert run_cli(["screen", "--spec", "nope"]) == 2
    assert "알 수 없는 스펙" in capsys.readouterr().err


# --------------------------------------------------------------------- status


def test_status_shows_quota_and_coverage(test_settings, monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        cli,
        "collection_status",
        lambda conn, settings: SimpleNamespace(
            dart_quota_remaining=19_480,
            dart_daily_budget=19_500,
            targets=2600,
            total_slots=114_400,
            collected_slots=57_200,
            coverage_pct=50.0,
        ),
    )
    monkeypatch.setattr(cli, "latest_ingestion_runs", lambda conn, *, limit=5: [])
    monkeypatch.setattr(cli, "latest_compute_run", lambda conn, run_id=None: None)
    monkeypatch.setattr(cli, "latest_screen_run", lambda conn: None)
    assert run_cli(["status"]) == 0
    out = capsys.readouterr().out
    assert "19480 / 19500" in out
    assert "57200 / 114400 (50.0%)" in out
    assert "l2_compute_run" in out and "l2_screen_run" in out


# --------------------------------------------------------------------- ingest


def test_ingest_corplist(test_settings, fake_dart_client, monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        cli,
        "ingest_corplist",
        lambda conn, client, store, settings: SimpleNamespace(
            corporations_upserted=100,
            securities_upserted=90,
            skipped_malformed=1,
            from_cache=False,
        ),
    )
    monkeypatch.setattr(
        cli,
        "ingest_company_profiles",
        lambda conn, client, store, settings: SimpleNamespace(
            targets=90,
            profiles_upserted=88,
            no_data=1,
            errors=1,
            cached=0,
            fetched=90,
            quota_exhausted=False,
        ),
    )
    assert run_cli(["ingest", "corplist"]) == 0
    out = capsys.readouterr().out
    assert "corporations upserted" in out and "profiles upserted" in out


def test_ingest_dart_bootstrap(test_settings, fake_dart_client, monkeypatch, capsys) -> None:
    seen: dict[str, object] = {}

    def fake_bootstrap(conn, client, store, settings, *, start_year, end_year, **kwargs):
        seen["start_year"] = start_year
        seen["end_year"] = end_year
        return SimpleNamespace(
            targets=2,
            total_slots=80,
            already_collected=10,
            completed=70,
            fetched=70,
            cached=0,
            failures=0,
            remaining=0,
            quota_exhausted=False,
            aborted=False,
        )

    monkeypatch.setattr(cli, "bootstrap_dart", fake_bootstrap)
    assert run_cli(["ingest", "dart", "--years", "2020-2021"]) == 0
    assert seen == {"start_year": 2020, "end_year": 2021}
    assert "bootstrap summary" in capsys.readouterr().out


def test_ingest_market(test_settings, monkeypatch, capsys) -> None:
    fake_fdr = SimpleNamespace(fetch_snapshot=lambda as_of: SimpleNamespace(records=[]))
    monkeypatch.setattr(cli, "FdrClient", lambda: fake_fdr)
    monkeypatch.setattr(cli, "persist_fetch", lambda *a, **k: 1)
    monkeypatch.setattr(
        cli,
        "normalize_snapshot",
        lambda conn, raw_id, day, records: SimpleNamespace(
            inserted_rows=2600, flags=(), new_security_codes=()
        ),
    )
    assert run_cli(["ingest", "market", "--date", "2024-01-02"]) == 0
    assert "snapshot 2024-01-02" in capsys.readouterr().out


def test_update(test_settings, fake_dart_client, monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        cli,
        "ingest_corplist",
        lambda conn, client, store, settings, force=False: SimpleNamespace(
            corporations_upserted=100, securities_upserted=90
        ),
    )
    monkeypatch.setattr(
        cli,
        "discover_filings",
        lambda conn, client, store, settings, *, start_date, end_date: SimpleNamespace(
            pages_fetched=1, new_filings=(), already_known=5
        ),
    )
    fake_fdr = SimpleNamespace(fetch_snapshot=lambda as_of: SimpleNamespace(records=[]))
    monkeypatch.setattr(cli, "FdrClient", lambda: fake_fdr)
    monkeypatch.setattr(cli, "persist_fetch", lambda *a, **k: 1)
    monkeypatch.setattr(
        cli,
        "normalize_snapshot",
        lambda conn, raw_id, day, records: SimpleNamespace(
            inserted_rows=10, flags=(), new_security_codes=()
        ),
    )
    assert run_cli(["update"]) == 0
    out = capsys.readouterr().out
    assert "update summary" in out and "filings ingested" in out
    assert "compute 생략" in out


def test_update_chains_compute_on_new_filings(
    test_settings, fake_dart_client, monkeypatch, capsys
) -> None:
    monkeypatch.setattr(
        cli,
        "ingest_corplist",
        lambda conn, client, store, settings, force=False: SimpleNamespace(
            corporations_upserted=100, securities_upserted=90
        ),
    )
    new_filing = SimpleNamespace(
        corp_code="00126380",
        receipt_no="20260731000001",
        business_year="2025",
        report_code="11013",
        revision_token="20260731000001",
    )
    monkeypatch.setattr(
        cli,
        "discover_filings",
        lambda conn, client, store, settings, *, start_date, end_date: SimpleNamespace(
            pages_fetched=1, new_filings=(new_filing,), already_known=5
        ),
    )
    monkeypatch.setattr(cli, "ingest_dart_report", lambda *a, **k: None)
    fake_fdr = SimpleNamespace(fetch_snapshot=lambda as_of: SimpleNamespace(records=[]))
    monkeypatch.setattr(cli, "FdrClient", lambda: fake_fdr)
    monkeypatch.setattr(cli, "persist_fetch", lambda *a, **k: 1)
    monkeypatch.setattr(
        cli,
        "normalize_snapshot",
        lambda conn, raw_id, day, records: SimpleNamespace(
            inserted_rows=10, flags=(), new_security_codes=()
        ),
    )
    calls: list[str] = []
    monkeypatch.setattr(
        cli,
        "recompute_indicators",
        lambda conn, snapshot, layer="all": calls.append(layer) or 7,
    )
    monkeypatch.setattr(
        cli,
        "latest_compute_run",
        lambda conn, run_id=None: SimpleNamespace(id=7, status="complete"),
    )
    assert run_cli(["update"]) == 0
    out = capsys.readouterr().out
    assert calls == ["all"]
    assert "run #7 complete" in out


def test_compute(test_settings, monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        cli, "recompute_indicators", lambda conn, snapshot, layer="all": 3
    )
    monkeypatch.setattr(
        cli,
        "latest_compute_run",
        lambda conn, run_id=None: SimpleNamespace(
            id=3,
            status="complete",
            available_as_of="2024-01-02T00:00:00Z",
            input_fingerprint="ab" * 32,
            finished_at="2024-01-03T00:00:00Z",
            detail_json=None,
        ),
    )
    assert run_cli(["compute", "--as-of", "2024-01-02"]) == 0
    assert "l2_compute_run 3" in capsys.readouterr().out


def test_compute_failed_run_exit_2(test_settings, monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        cli, "recompute_indicators", lambda conn, snapshot, layer="all": 4
    )
    monkeypatch.setattr(
        cli,
        "latest_compute_run",
        lambda conn, run_id=None: SimpleNamespace(
            id=4,
            status="failed",
            available_as_of="-",
            input_fingerprint="0" * 64,
            finished_at="-",
            detail_json='{"error": "boom"}',
        ),
    )
    assert run_cli(["compute"]) == 2
    assert "실패" in capsys.readouterr().err
