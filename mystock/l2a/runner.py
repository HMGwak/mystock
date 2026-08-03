"""Read-only Layer 1b calculation and atomic Layer 2a reconciliation."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from mystock.config import Settings
from mystock.db.storage.connection import (
    apply_schema,
    assert_layer1b_a2_schema,
    assert_layer2a_schema,
    connect,
    connect_layer1b_readonly,
    open_layer2a,
)
from mystock.l2a.context import SnapshotValue, calculate_snapshot
from mystock.l2a.loader import load_l1b_snapshot
from mystock.l2a.publisher import ReconcileResult, reconcile_snapshot
from mystock.l2a.registry import MAP_PATH, load_indicator_map_for_connection


class L2aRunError(RuntimeError):
    """Stable path/schema failure raised before Layer 2a writes."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


def _same_database_path(first: Path, second: Path) -> bool:
    if first.resolve(strict=False) == second.resolve(strict=False):
        return True
    try:
        return os.path.samefile(first, second)
    except FileNotFoundError:
        return False


def _load_values(
    source: Path,
    target: Path,
    indicator_map_path: Path | str,
) -> tuple[SnapshotValue, ...]:
    if _same_database_path(source, target):
        raise L2aRunError("same_database_path", "L1b and L2a paths must differ")
    try:
        l1b = connect_layer1b_readonly(source)
    except FileNotFoundError as error:
        raise L2aRunError("l1b_missing", str(source)) from error
    try:
        try:
            assert_layer1b_a2_schema(l1b)
        except RuntimeError as error:
            raise L2aRunError("l1b_incompatible", str(error)) from error
        definitions = load_indicator_map_for_connection(l1b, indicator_map_path)
        return calculate_snapshot(load_l1b_snapshot(l1b), definitions)
    finally:
        l1b.rollback()
        l1b.close()


def run_layer2a_paths(
    layer1b_path: Path | str,
    layer2a_path: Path | str,
    *,
    indicator_map_path: Path | str = MAP_PATH,
) -> ReconcileResult:
    """Run one path-based read-only calculation for CLI and controlled QA."""
    source = Path(layer1b_path)
    target = Path(layer2a_path)
    values = _load_values(source, target, indicator_map_path)
    l2a = open_layer2a(target)
    try:
        return reconcile_snapshot(l2a, values)
    finally:
        l2a.close()


def _candidate_artifacts(target: Path) -> tuple[Path, Path, Path]:
    return target, Path(f"{target}-wal"), Path(f"{target}-shm")


def _cleanup_candidate(target: Path) -> None:
    for artifact in _candidate_artifacts(target):
        try:
            artifact.unlink()
        except FileNotFoundError:
            pass


def _staging_candidate(target: Path) -> Path:
    descriptor, raw_path = tempfile.mkstemp(
        dir=target.parent,
        prefix=f".{target.name}.",
        suffix=".tmp",
    )
    os.close(descriptor)
    return Path(raw_path)


def build_layer2a_candidate(
    layer1b_next_path: Path | str,
    layer2a_next_path: Path | str,
    *,
    indicator_map_path: Path | str = MAP_PATH,
) -> ReconcileResult:
    """Build one fresh next database and remove partial artifacts on failure."""
    source = Path(layer1b_next_path)
    target = Path(layer2a_next_path)
    if any(os.path.lexists(artifact) for artifact in _candidate_artifacts(target)):
        raise L2aRunError("candidate_exists", str(target))
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as error:
        raise L2aRunError("candidate_exists", str(target)) from error
    os.close(descriptor)
    staging: Path | None = None
    try:
        values = _load_values(source, target, indicator_map_path)
        staging = _staging_candidate(target)
        l2a = connect(staging)
        try:
            apply_schema(l2a, "layer2a.sql")
            assert_layer2a_schema(l2a)
            result = reconcile_snapshot(l2a, values)
        finally:
            l2a.close()
        os.replace(staging, target)
        staging = None
        return result
    except BaseException:
        if staging is not None:
            _cleanup_candidate(staging)
        _cleanup_candidate(target)
        raise


def run_layer2a(settings: Settings | None = None) -> ReconcileResult:
    """Run all registered indicators using fixed active Settings paths."""
    current = Settings() if settings is None else settings
    return run_layer2a_paths(current.layer1b_db, current.layer2a_db)
