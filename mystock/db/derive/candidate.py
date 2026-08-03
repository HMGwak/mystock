"""Build and validate the fixed Layer 1b cutover candidate from Layer 1a."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mystock.config import Settings
from mystock.db.derive import attached_layer1a
from mystock.db.derive.accounts import derive_accounts
from mystock.db.derive.corporation import derive_corporation
from mystock.db.derive.filing import derive_filing
from mystock.db.derive.fiscal_calendar import derive_fiscal_calendar
from mystock.db.derive.identity_audit import derive_identity_audit
from mystock.db.derive.market_cap import derive_market_cap
from mystock.db.derive.price import derive_price
from mystock.db.storage.connection import (
    assert_layer1b_a2_schema,
    open_layer1b,
    sqlite_uri,
)

BuildStep = Callable[..., Any]

_BUILD_STEPS: tuple[tuple[str, BuildStep], ...] = (
    ("corp", derive_corporation),
    ("price", derive_price),
    ("fiscal_calendar", derive_fiscal_calendar),
    ("identity_audit", derive_identity_audit),
    ("filing", derive_filing),
    ("accounts", derive_accounts),
    ("market_cap", derive_market_cap),
)


class CandidateBuildError(RuntimeError):
    """An expected operational refusal from the candidate surface."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class CandidateBuildResult:
    """Deterministic validation evidence for one completed candidate."""

    target: Path
    step_counts: dict[str, int]
    table_counts: dict[str, int]
    identity_status_counts: dict[str, int]
    identity_source_counts: dict[str, int]
    foreign_key_violations: int
    latest_payload_mismatches: int
    logical_sha256: str


def _target_artifacts(target: Path) -> tuple[Path, Path, Path]:
    return target, Path(f"{target}-wal"), Path(f"{target}-shm")


def _refuse_existing_target(target: Path) -> None:
    existing = [path for path in _target_artifacts(target) if os.path.lexists(path)]
    if existing:
        names = ", ".join(path.name for path in existing)
        raise CandidateBuildError("candidate_exists", f"refusing existing artifact(s): {names}")


def _probe_source(source: Path) -> None:
    """Prove L1a can be opened read-only without creating it or its parent."""
    if not os.path.lexists(source) or not source.is_file():
        raise CandidateBuildError("l1a_not_found", f"source database not found: {source}")
    try:
        conn = sqlite3.connect(sqlite_uri(source, mode="ro"), uri=True)
        try:
            conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
        finally:
            conn.close()
    except sqlite3.Error as error:
        raise CandidateBuildError(
            "l1a_not_found", f"source database is unreadable: {source}"
        ) from error


def _reserve_target(target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as error:
        raise CandidateBuildError(
            "candidate_exists", f"refusing existing artifact: {target}"
        ) from error
    os.close(descriptor)


def _cleanup_failed_candidate(target: Path) -> None:
    for artifact in reversed(_target_artifacts(target)):
        try:
            artifact.unlink()
        except FileNotFoundError:
            pass


def _staging_path(target: Path) -> Path:
    descriptor, raw_path = tempfile.mkstemp(
        dir=target.parent,
        prefix=f".{target.name}.",
        suffix=".tmp",
    )
    os.close(descriptor)
    return Path(raw_path)


def _tables(conn: sqlite3.Connection) -> tuple[str, ...]:
    return tuple(
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    )


def _table_counts(conn: sqlite3.Connection) -> dict[str, int]:
    return {
        table: int(conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0])
        for table in _tables(conn)
    }


def _group_counts(conn: sqlite3.Connection, column: str) -> dict[str, int]:
    return {
        str(row[0]): int(row[1])
        for row in conn.execute(
            f"SELECT {column}, COUNT(*) FROM fiscal_period "
            f"WHERE {column} IS NOT NULL GROUP BY {column} ORDER BY {column}"
        )
    }


def _request_key(params_json: object) -> tuple[str, str, str, str] | None:
    try:
        params = json.loads(str(params_json))
        values = [
            str(params[name]) for name in ("corp_code", "bsns_year", "reprt_code", "fs_div")
        ]
    except (KeyError, TypeError, json.JSONDecodeError):
        return None
    if values[3] not in {"CFS", "OFS"}:
        return None
    return values[0], values[1], values[2], values[3]


def _latest_payload_mismatches(conn: sqlite3.Connection) -> int:
    """Check every emitted provenance row uses its request key's latest success."""
    latest: dict[tuple[str, str, str, str], int] = {}
    rows = conn.execute(
        """
        SELECT id, params_json
        FROM l1a.fetch
        WHERE source='dart' AND endpoint='fnlttSinglAcntAll.json'
          AND api_status='000' AND (http_status IS NULL OR http_status=200)
        ORDER BY fetched_at DESC, id DESC
        """
    )
    for row in rows:
        key = _request_key(row["params_json"])
        if key is not None:
            latest.setdefault(key, int(row["id"]))

    mismatches = 0
    for row in conn.execute(
        "SELECT corp_code, dart_bsns_year, reprt_code, fs_div, fetch_id "
        "FROM financial_provenance"
    ):
        key = (
            str(row["corp_code"]),
            str(row["dart_bsns_year"]),
            str(row["reprt_code"]),
            str(row["fs_div"]),
        )
        if latest.get(key) != int(row["fetch_id"]):
            mismatches += 1
    return mismatches


def _logical_sha256(conn: sqlite3.Connection) -> str:
    """Hash schema and rows canonically, independent of SQLite page layout."""
    digest = hashlib.sha256()
    objects = conn.execute(
        """
        SELECT type, name, tbl_name, sql
        FROM sqlite_master
        WHERE name NOT LIKE 'sqlite_%'
        ORDER BY type, name
        """
    )
    for row in objects:
        digest.update(
            json.dumps(tuple(row), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        )
        digest.update(b"\n")
    for table in _tables(conn):
        columns = tuple(str(row[1]) for row in conn.execute(f'PRAGMA table_info("{table}")'))
        order = ", ".join(f'"{column}"' for column in columns)
        digest.update(f"TABLE:{table}\n".encode())
        for row in conn.execute(f'SELECT * FROM "{table}" ORDER BY {order}'):
            digest.update(
                json.dumps(tuple(row), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            )
            digest.update(b"\n")
    return digest.hexdigest()


def _validate(
    conn: sqlite3.Connection, target: Path, step_counts: dict[str, int]
) -> CandidateBuildResult:
    assert_layer1b_a2_schema(conn)
    violations = list(conn.execute("PRAGMA foreign_key_check"))
    if violations:
        raise RuntimeError(f"candidate foreign-key violations: {len(violations)}")

    table_counts = _table_counts(conn)
    statuses = _group_counts(conn, "identity_status")
    sources = _group_counts(conn, "source")
    if sum(statuses.values()) != table_counts["fiscal_period"]:
        raise RuntimeError("candidate fiscal-period status counts do not reconcile")
    if sum(sources.values()) != statuses.get("resolved", 0):
        raise RuntimeError("candidate fiscal-period source counts do not reconcile")
    mismatches = _latest_payload_mismatches(conn)
    if mismatches:
        raise RuntimeError(f"candidate latest-payload mismatches: {mismatches}")
    return CandidateBuildResult(
        target=target,
        step_counts=dict(sorted(step_counts.items())),
        table_counts=table_counts,
        identity_status_counts=statuses,
        identity_source_counts=sources,
        foreign_key_violations=0,
        latest_payload_mismatches=0,
        logical_sha256=_logical_sha256(conn),
    )


def build_candidate(layer1a_path: Path | str, candidate_path: Path | str) -> CandidateBuildResult:
    """Create one new candidate from existing L1a, or leave no candidate."""
    source = Path(layer1a_path)
    target = Path(candidate_path)
    _refuse_existing_target(target)
    _probe_source(source)
    _reserve_target(target)

    conn: sqlite3.Connection | None = None
    staging: Path | None = None
    try:
        staging = _staging_path(target)
        conn = open_layer1b(staging)
        step_counts: dict[str, int] = {}
        with attached_layer1a(conn, source):
            conn.execute("BEGIN IMMEDIATE")
            try:
                for name, step in _BUILD_STEPS:
                    result = step(conn, source, commit=False)
                    step_counts[name] = int(
                        getattr(result, "confirmed", getattr(result, "quarantined_cells", result))
                    )
                validation = _validate(conn, target, step_counts)
            except Exception:
                conn.rollback()
                raise
            else:
                conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        journal_mode = str(conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0])
        if journal_mode.lower() != "delete":
            raise RuntimeError(f"candidate journal mode remained {journal_mode}")
        conn.close()
        conn = None
        os.replace(staging, target)
        staging = None
        return validation
    except Exception:
        if conn is not None:
            conn.close()
            conn = None
        if staging is not None:
            _cleanup_failed_candidate(staging)
        _cleanup_failed_candidate(target)
        raise
    finally:
        if conn is not None:
            conn.close()


def build_candidate_from_data_root(data_root: Path | str) -> CandidateBuildResult:
    """Build the fixed candidate from the fixed preserved Layer 1a path."""
    root = Path(data_root)
    return build_candidate(root / "db" / "layer1a.db", root / "db" / "layer1b.next.db")


def main() -> int:
    """Run the fixed, option-free maintenance surface before CLI wiring."""
    settings = Settings()
    try:
        result = build_candidate_from_data_root(settings.data_root)
    except CandidateBuildError as error:
        print(f"fail {error}", file=sys.stderr)
        return 1
    except Exception as error:
        print(f"fail unexpected_error: {error}", file=sys.stderr)
        return 1
    print(
        "success "
        + json.dumps(
            {
                "counts": result.table_counts,
                "identity_statuses": result.identity_status_counts,
                "logical_sha256": result.logical_sha256,
                "target": str(result.target),
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
