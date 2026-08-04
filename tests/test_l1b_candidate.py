"""Phase D candidate builds are isolated, atomic, and deterministic."""

from __future__ import annotations

import hashlib
import os
import sqlite3
from pathlib import Path

import pytest

from mystock.l1b import candidate
from mystock.manage.connection import open_layer1a, open_layer1b


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _empty_source(path: Path) -> None:
    open_layer1a(path).close()


def test_candidate_build_refuses_every_existing_target_artifact_before_open(
    tmp_path: Path,
) -> None:
    source = tmp_path / "layer1a.db"
    _empty_source(source)

    for suffix in ("", "-wal", "-shm"):
        target = tmp_path / "layer1b.next.db"
        artifact = Path(f"{target}{suffix}")
        artifact.write_bytes(b"operator-owned")
        before = _sha256(artifact)

        with pytest.raises(candidate.CandidateBuildError, match="candidate_exists") as error:
            candidate.build_candidate(source, target)

        assert error.value.code == "candidate_exists"
        assert _sha256(artifact) == before
        artifact.unlink()


def test_candidate_build_treats_dangling_symlink_as_existing(tmp_path: Path) -> None:
    source = tmp_path / "layer1a.db"
    _empty_source(source)
    target = tmp_path / "layer1b.next.db"
    os.symlink(tmp_path / "missing-link-target", target)

    with pytest.raises(candidate.CandidateBuildError) as error:
        candidate.build_candidate(source, target)

    assert error.value.code == "candidate_exists"
    assert target.is_symlink()


def test_candidate_build_does_not_create_missing_source_or_partial_target(tmp_path: Path) -> None:
    source = tmp_path / "missing" / "layer1a.db"
    target = tmp_path / "db" / "layer1b.next.db"

    with pytest.raises(candidate.CandidateBuildError) as error:
        candidate.build_candidate(source, target)

    assert error.value.code == "l1a_not_found"
    assert not source.exists()
    assert not target.exists()
    assert not Path(f"{target}-wal").exists()
    assert not Path(f"{target}-shm").exists()


def test_candidate_build_removes_database_and_sidecars_after_derive_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "layer1a.db"
    target = tmp_path / "layer1b.next.db"
    _empty_source(source)

    def write_then_fail(conn: sqlite3.Connection, _source: Path, *, commit: bool) -> int:
        assert commit is False
        conn.execute("INSERT INTO meta(key, value) VALUES ('partial', 'forbidden')")
        raise RuntimeError("injected failure")

    monkeypatch.setattr(candidate, "_BUILD_STEPS", (("injected", write_then_fail),))

    with pytest.raises(RuntimeError, match="injected failure"):
        candidate.build_candidate(source, target)

    assert not target.exists()
    assert not Path(f"{target}-wal").exists()
    assert not Path(f"{target}-shm").exists()
    assert _sha256(source)


def test_candidate_build_validates_exact_schema_and_is_logically_deterministic(
    tmp_path: Path,
) -> None:
    source = tmp_path / "layer1a.db"
    first_path = tmp_path / "first.next.db"
    second_path = tmp_path / "second.next.db"
    _empty_source(source)
    source_before = _sha256(source)

    first = candidate.build_candidate(source, first_path)
    second = candidate.build_candidate(source, second_path)

    expected_tables = {
        "corp",
        "filing",
        "financial_provenance",
        "financial_quarantine",
        "fiscal_period",
        "fs_bs",
        "fs_cf",
        "fs_is",
        "identity_quarantine",
        "market_cap_daily",
        "meta",
        "price_daily",
    "dividend",
    "index_daily",
    "stock_beta",
    "rate_daily",
    }
    assert set(first.table_counts) == expected_tables
    assert first.foreign_key_violations == 0
    assert first.identity_status_counts == {}
    assert first.identity_source_counts == {}
    assert first.latest_payload_mismatches == 0
    assert first.logical_sha256 == second.logical_sha256
    assert first.table_counts == second.table_counts
    assert _sha256(source) == source_before


def test_candidate_build_preserves_unrelated_live_l1b_bytes(tmp_path: Path) -> None:
    source = tmp_path / "layer1a.db"
    target = tmp_path / "layer1b.next.db"
    live = tmp_path / "layer1b.db"
    _empty_source(source)
    live.write_bytes(b"pre-A2-live-database")
    before = _sha256(live)

    report = candidate.build_candidate(source, target)

    assert report.target == target
    assert _sha256(live) == before


def test_candidate_build_from_data_root_uses_only_fixed_database_paths(tmp_path: Path) -> None:
    source = tmp_path / "db" / "layer1a.db"
    _empty_source(source)

    report = candidate.build_candidate_from_data_root(tmp_path)

    assert report.target == tmp_path / "db" / "layer1b.next.db"
    assert report.target.exists()
    assert not Path(f"{report.target}-wal").exists()
    assert not Path(f"{report.target}-shm").exists()
    conn = sqlite3.connect(report.target)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    finally:
        conn.close()


def test_candidate_build_cannot_follow_reserved_target_symlink_swap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "layer1a.db"
    target = tmp_path / "layer1b.next.db"
    live = tmp_path / "layer1b.db"
    _empty_source(source)
    conn = open_layer1b(live)
    conn.execute("INSERT INTO meta(key, value) VALUES ('sentinel', 'operator-owned')")
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    before = _sha256(live)
    reserve_target = candidate._reserve_target

    def reserve_then_swap(path: Path) -> None:
        reserve_target(path)
        path.unlink()
        path.symlink_to(live)

    monkeypatch.setattr(candidate, "_reserve_target", reserve_then_swap)

    report = candidate.build_candidate(source, target)

    assert report.target == target
    assert not target.is_symlink()
    assert _sha256(live) == before
