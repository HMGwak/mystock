"""Phase I fixed-path CLI and compact collision-safe report contracts."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

import mystock.cli as cli
from mystock.config import Settings
from mystock.l2a.registry import IndicatorMapError
from mystock.manage.connection import open_layer1b

FIXED_TIME = datetime(2026, 8, 3, 1, 2, 3, tzinfo=UTC)


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_l1b(path: Path, *, is_currency: str = "KRW", bs_currency: str = "KRW") -> None:
    conn = open_layer1b(path)
    conn.execute(
        """
        INSERT INTO fiscal_period VALUES
        ('c1','2025-12-31','11011','2025','2025-01-01',12,2025,4,
         '2025-12-31',0,'resolved','annual_report','{}')
        """
    )
    conn.execute(
        """
        INSERT INTO fs_bs (
            corp_code,period_end,reprt_code,dart_bsns_year,fs_div,currency,
            total_liabilities,total_equity,source_rcept_no
        ) VALUES ('c1','2025-12-31','11011','2025','CFS',?,80,20,'r1')
        """,
        (bs_currency,),
    )
    conn.execute(
        """
        INSERT INTO fs_is (
            corp_code,period_end,reprt_code,dart_bsns_year,fs_div,sj_div,
            period_start,period_months,currency,net_income_parent,
            operating_profit,revenue,source_rcept_no
        ) VALUES (
            'c1','2025-12-31','11011','2025','CFS','IS',
            '2025-01-01',12,?,5,10,100,'r1'
        )
        """,
        (is_currency,),
    )
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()


def _reports(root: Path) -> list[Path]:
    return sorted((root / "logs").glob("l2a-*.json"))


def _payload(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _problem_code(path: Path) -> str:
    problem = _payload(path)["problem"]
    assert isinstance(problem, dict)
    code = problem.get("code")
    assert isinstance(code, str)
    return code


def test_settings_derive_all_fixed_l2_paths(tmp_path: Path) -> None:
    settings = Settings(data_root=tmp_path)

    assert settings.layer1b_next_db == tmp_path / "db" / "layer1b.next.db"
    assert settings.layer2a_next_db == tmp_path / "db" / "layer2a.next.db"
    assert settings.logs_dir == tmp_path / "logs"
    assert settings.legacy_dir == tmp_path / "legacy"


def test_help_exposes_only_fixed_l2a_commands(capsys: pytest.CaptureFixture[str]) -> None:
    parser = cli.build_parser()
    assert parser.prog == "mystock"

    with pytest.raises(SystemExit) as captured:
        parser.parse_args(["l2a", "--help"])

    assert captured.value.code == 0
    output = capsys.readouterr().out
    assert "run" in output
    assert "build-candidate" in output
    assert "--layer1b" not in output
    assert "--layer2a" not in output
    assert "--indicator-map" not in output


def test_run_success_is_concise_and_report_is_aggregate_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DATA_ROOT", str(tmp_path))
    monkeypatch.setattr("mystock.l2a.reports.utcnow", lambda: FIXED_TIME)
    source = tmp_path / "db" / "layer1b.db"
    _make_l1b(source)
    before = _hash(source)

    assert cli.main(["l2a", "run"]) == 0

    output = capsys.readouterr().out.strip().splitlines()
    assert len(output) == 1
    assert output[0].startswith("success ")
    assert "inserted=39" in output[0]
    assert _hash(source) == before
    report = _reports(tmp_path)[0]
    assert report.name == "l2a-260803-010203.json"
    payload = _payload(report)
    assert set(payload) == {
        "command",
        "started_at",
        "finished_at",
        "outcome",
        "total",
        "inserted",
        "updated",
        "unchanged",
        "deleted",
        "status_counts",
    }
    assert payload["status_counts"] == {"missing": 35, "ok": 4}
    assert "c1" not in report.read_text(encoding="utf-8")


def test_missing_and_incompatible_l1b_fail_with_reports_before_target_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DATA_ROOT", str(tmp_path))
    monkeypatch.setattr("mystock.l2a.reports.utcnow", lambda: FIXED_TIME)

    assert cli.main(["l2a", "run"]) == 1
    first_report = tmp_path / "logs" / "l2a-260803-010203.json"
    assert _problem_code(first_report) == "l1b_missing"
    assert not (tmp_path / "db" / "layer2a.db").exists()

    source = tmp_path / "db" / "layer1b.db"
    source.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(source)
    conn.execute("CREATE TABLE legacy_fs_bs (corp_code TEXT)")
    conn.commit()
    conn.close()
    before = _hash(source)

    assert cli.main(["l2a", "run"]) == 1
    second_report = tmp_path / "logs" / "l2a-260803-010203-02.json"
    assert _problem_code(second_report) == "l1b_incompatible"
    assert _hash(source) == before
    assert not (tmp_path / "db" / "layer2a.db").exists()
    assert all(line.startswith("fail ") for line in capsys.readouterr().out.splitlines())


def test_build_candidate_uses_next_paths_and_refuses_overwrite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DATA_ROOT", str(tmp_path))
    monkeypatch.setattr("mystock.l2a.reports.utcnow", lambda: FIXED_TIME)
    source = tmp_path / "db" / "layer1b.next.db"
    live = tmp_path / "db" / "layer2a.db"
    _make_l1b(source)
    live.write_bytes(b"live-l2a-sentinel")
    source_before, live_before = _hash(source), _hash(live)

    assert cli.main(["l2a", "build-candidate"]) == 0
    target = tmp_path / "db" / "layer2a.next.db"
    target_before = _hash(target)
    assert cli.main(["l2a", "build-candidate"]) == 1

    assert _hash(source) == source_before
    assert _hash(live) == live_before
    assert _hash(target) == target_before
    failure = tmp_path / "logs" / "l2a-260803-010203-02.json"
    assert _problem_code(failure) == "candidate_exists"
    assert capsys.readouterr().out.count("success ") == 1


def test_unit_mismatch_is_successful_run_status_not_cli_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATA_ROOT", str(tmp_path))
    monkeypatch.setattr("mystock.l2a.reports.utcnow", lambda: FIXED_TIME)
    _make_l1b(
        tmp_path / "db" / "layer1b.db",
        is_currency="USD",
        bs_currency="KRW",
    )

    assert cli.main(["l2a", "run"]) == 0

    assert _payload(_reports(tmp_path)[0])["status_counts"] == {
        "invalid_input": 19,
        "missing": 17,
        "ok": 3,
    }


def test_malformed_map_failure_is_structured_and_secret_free(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATA_ROOT", str(tmp_path))
    monkeypatch.setattr("mystock.l2a.reports.utcnow", lambda: FIXED_TIME)

    def fail(_settings: Settings) -> object:
        raise IndicatorMapError("malformed_indicator_map", "bad map DART_API_KEY=secret")

    monkeypatch.setattr(cli, "run_layer2a", fail)

    assert cli.main(["l2a", "run"]) == 1

    text = _reports(tmp_path)[0].read_text(encoding="utf-8")
    assert _problem_code(_reports(tmp_path)[0]) == "malformed_indicator_map"
    assert "secret" not in text
    assert "DART_API_KEY" not in text


def test_failure_report_redacts_other_credential_wording(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATA_ROOT", str(tmp_path))
    monkeypatch.setattr("mystock.l2a.reports.utcnow", lambda: FIXED_TIME)

    def fail(_settings: Settings) -> object:
        raise IndicatorMapError(
            "malformed_indicator_map",
            "crtfc_key=hunter2 credential=opensesame",
        )

    monkeypatch.setattr(cli, "run_layer2a", fail)

    assert cli.main(["l2a", "run"]) == 1

    text = _reports(tmp_path)[0].read_text(encoding="utf-8")
    assert "hunter2" not in text
    assert "opensesame" not in text


def test_report_collision_allocates_suffix_without_overwrite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DATA_ROOT", str(tmp_path))
    monkeypatch.setattr("mystock.l2a.reports.utcnow", lambda: FIXED_TIME)
    logs = tmp_path / "logs"
    logs.mkdir()
    first = logs / "l2a-260803-010203.json"
    first.write_text("sentinel", encoding="utf-8")

    assert cli.main(["l2a", "run"]) == 1

    assert first.read_text(encoding="utf-8") == "sentinel"
    assert (logs / "l2a-260803-010203-02.json").exists()
