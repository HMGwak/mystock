"""SQL migration runner (stdlib sqlite3 only; no Alembic/SQLAlchemy).

Migrations are ``NNNN_name.sql`` files in ``storage/migrations/``. Rules:
- Applied in ascending version order.
- Each applied file's sha256 is recorded in the bookkeeping table
  (``schema_migration`` before 0002, renamed ``meta_schema_migration`` by 0002);
  if an applied file's bytes later change, the runner refuses to proceed
  (never edit an applied migration - add a new file instead).
- Each migration runs inside one transaction together with its bookkeeping
  insert; the insert targets whichever bookkeeping table name exists after
  the migration body ran (0002 renames the table mid-migration).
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


# The bookkeeping table was created as schema_migration in 0001 and renamed
# meta_schema_migration in 0002; both names are recognized so pre- and
# post-rename databases are enforced identically.
_BOOKKEEPING_TABLES = ("meta_schema_migration", "schema_migration")


def _bookkeeping_table(conn: sqlite3.Connection) -> str | None:
    """Return the name of the migration bookkeeping table, or None if absent."""
    for name in _BOOKKEEPING_TABLES:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        if exists:
            return name
    return None


def _applied(conn: sqlite3.Connection) -> dict[str, str]:
    """Return {version: sha256} of applied migrations ({} before the bookkeeping table exists)."""
    table = _bookkeeping_table(conn)
    if table is None:
        return {}
    return {
        version: sha256
        for version, sha256 in conn.execute(f"SELECT version, sha256 FROM {table}")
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
    try:
        # BEGIN + migration body first: the bookkeeping insert is built only
        # after the body ran, because 0002 renames the bookkeeping table
        # (schema_migration -> meta_schema_migration) inside its own body.
        # executescript leaves the explicit BEGIN transaction open, so the
        # insert below joins the same transaction and commit() is atomic.
        conn.executescript(f"BEGIN;\n{sql}")
        table = _bookkeeping_table(conn)
        if table is None:
            conn.rollback()
            raise MigrationError(
                f"failed to apply {migration.path.name}: "
                "no migration bookkeeping table exists after the migration body"
            )
        conn.execute(
            f"INSERT INTO {table} (version, name, sha256, applied_at) VALUES (?, ?, ?, ?)",
            (migration.version, migration.name, migration.sha256, applied_at),
        )
        conn.commit()
    except sqlite3.Error as exc:
        conn.rollback()
        raise MigrationError(f"failed to apply {migration.path.name}: {exc}") from exc
