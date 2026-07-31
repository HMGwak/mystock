"""SQL migration runner (stdlib sqlite3 only; no Alembic/SQLAlchemy).

Migrations are ``NNNN_name.sql`` files in ``storage/migrations/``. Rules:
- Applied in ascending version order.
- Each applied file's sha256 is recorded in ``schema_migration``; if an applied
  file's bytes later change, the runner refuses to proceed (never edit an
  applied migration - add a new file instead).
- Each migration runs inside one transaction together with its
  ``schema_migration`` insert.
- Before applying pending migrations to an existing non-empty database file,
  the runner takes a backup copy via sqlite3's backup API.
"""

import hashlib
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from mystock.storage import database

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
_FILE_RE = re.compile(r"^(\d{4,})_(.+)\.sql$")


class MigrationError(Exception):
    """Raised for checksum tampering, duplicate versions, or a failed apply."""


@dataclass(frozen=True)
class MigrationFile:
    version: str
    name: str
    path: Path
    sha256: str


def discover(migrations_dir: Path | None = None) -> list[MigrationFile]:
    """List migration files in version order; duplicate versions are an error."""
    directory = migrations_dir or MIGRATIONS_DIR
    files: list[MigrationFile] = []
    for path in sorted(directory.iterdir()):
        match = _FILE_RE.match(path.name)
        if not match:
            continue
        version, name = match.groups()
        files.append(
            MigrationFile(
                version=version,
                name=name,
                path=path,
                sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            )
        )
    files.sort(key=lambda f: f.version)
    seen: set[str] = set()
    for f in files:
        if f.version in seen:
            raise MigrationError(f"duplicate migration version {f.version}")
        seen.add(f.version)
    return files


def _applied(conn: sqlite3.Connection) -> dict[str, str]:
    """Return {version: sha256} of applied migrations ({} before schema_migration exists)."""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migration'"
    ).fetchone()
    if not exists:
        return {}
    return {
        version: sha256
        for version, sha256 in conn.execute("SELECT version, sha256 FROM schema_migration")
    }


def migrate(
    conn: sqlite3.Connection, migrations_dir: Path | None = None
) -> list[MigrationFile]:
    """Apply pending migrations; return the newly applied files.

    Raises MigrationError if an already-applied file's checksum changed.
    A second call on an up-to-date database is a no-op (returns []).
    """
    files = discover(migrations_dir)
    applied = _applied(conn)

    for f in files:
        if f.version in applied and applied[f.version] != f.sha256:
            raise MigrationError(
                f"migration {f.path.name} was already applied but its checksum changed "
                f"(applied sha256 {applied[f.version]}, file sha256 {f.sha256}); "
                "applied migrations are immutable - add a new migration instead"
            )

    pending = [f for f in files if f.version not in applied]
    if not pending:
        return []

    db_file = database.database_file(conn)
    has_tables = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone()
    if db_file is not None and has_tables and db_file.exists() and db_file.stat().st_size > 0:
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
        database.backup(conn, db_file.with_name(f"{db_file.name}.backup-{stamp}"))

    for f in pending:
        _apply(conn, f)
    return pending


def _apply(conn: sqlite3.Connection, migration: MigrationFile) -> None:
    """Apply one migration file + record its checksum, atomically."""
    sql = migration.path.read_text(encoding="utf-8")
    applied_at = datetime.now(UTC).isoformat(timespec="milliseconds")
    record = (
        "INSERT INTO schema_migration (version, name, sha256, applied_at) VALUES ("
        f"'{migration.version}', "
        f"'{migration.name.replace(chr(39), chr(39) * 2)}', "
        f"'{migration.sha256}', "
        f"'{applied_at}'"
        ");"
    )
    try:
        # executescript runs the whole string; explicit BEGIN/COMMIT makes the
        # DDL and the bookkeeping insert one transaction.
        conn.executescript(f"BEGIN;\n{sql}\n{record}\nCOMMIT;")
    except sqlite3.Error as exc:
        conn.rollback()
        raise MigrationError(f"failed to apply {migration.path.name}: {exc}") from exc
