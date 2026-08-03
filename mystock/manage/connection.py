"""SQLite connections and schema application.

Layer 1a needs no migration machinery: the database is rebuildable from
``data/l1_raw/`` at any time, so changing the schema means deleting the file
and reloading. ``apply_schema`` just runs a ``CREATE TABLE IF NOT EXISTS``
script, which is idempotent.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from urllib.parse import quote

SCHEMA_DIR = Path(__file__).resolve().parent

# WAL survives reader/writer overlap; foreign_keys is off by default in SQLite.
_PRAGMAS = (
    "PRAGMA journal_mode=WAL",
    "PRAGMA foreign_keys=ON",
    "PRAGMA busy_timeout=5000",
    "PRAGMA synchronous=NORMAL",
)

def sqlite_uri(db_path: Path | str, *, mode: str | None = None) -> str:
    """Build a SQLite URI filename for ``db_path``.

    The path is percent-escaped so a ``?`` or ``#`` in a directory name cannot
    be read as URI syntax; ``mode`` is what pins an attachment to ``ro``.
    """
    uri = f"file:{quote(str(db_path))}"
    return uri if mode is None else f"{uri}?mode={mode}"


def connect(db_path: Path | str, *, uri: bool = False) -> sqlite3.Connection:
    """Open (creating parent dirs) and configure a SQLite connection.

    ``uri=True`` turns on SQLite's URI filename handling for this connection,
    which is also what lets a later ``ATTACH`` on it honour ``mode=ro``.
    """
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(sqlite_uri(path) if uri else path, uri=uri)
    conn.row_factory = sqlite3.Row
    for pragma in _PRAGMAS:
        conn.execute(pragma)
    return conn


def apply_schema(conn: sqlite3.Connection, schema_name: str = "layer1a.sql") -> None:
    """Run a schema script. Idempotent - every statement is IF NOT EXISTS."""
    sql = (SCHEMA_DIR / schema_name).read_text(encoding="utf-8")
    with conn:
        conn.executescript(sql)


def open_layer1a(db_path: Path | str) -> sqlite3.Connection:
    """Connect to layer1a.db with its schema applied."""
    conn = connect(db_path)
    apply_schema(conn, "layer1a.sql")
    return conn


def _schema_shape(conn: sqlite3.Connection) -> dict[str, object]:
    """Table -> exact columns, keys, constraints, strictness, and indexes."""
    shape: dict[str, object] = {}
    tables = [
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
    ]
    for table in tables:
        columns = list(conn.execute(f"PRAGMA table_info({table})"))
        table_sql_row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        ).fetchone()
        table_sql = " ".join(str(table_sql_row[0]).split())
        indexes = []
        for index in sorted(
            conn.execute(f"PRAGMA index_list({table})"),
            key=lambda row: str(row[1]),
        ):
            name = str(index[1])
            index_sql_row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='index' AND name=?",
                (name,),
            ).fetchone()
            index_sql = (
                ""
                if index_sql_row is None or index_sql_row[0] is None
                else " ".join(str(index_sql_row[0]).split())
            )
            indexes.append(
                (
                    name,
                    int(index[2]),
                    str(index[3]),
                    int(index[4]),
                    tuple(
                        str(row[2])
                        for row in conn.execute(f'PRAGMA index_info("{name}")')
                    ),
                    index_sql,
                )
            )
        shape[table] = (
            tuple((str(row[1]), str(row[2]).upper(), int(row[3]), row[4]) for row in columns),
            tuple(str(row[1]) for row in sorted(columns, key=lambda row: row[5]) if row[5]),
            frozenset(
                (row[2], row[3], row[4], row[5], row[6])
                for row in conn.execute(f"PRAGMA foreign_key_list({table})")
            ),
            table_sql,
            tuple(indexes),
        )
    return shape


def _layer1b_reference_shape() -> dict[str, object]:
    """The shape the shipped ``layer1b.sql`` produces, built in memory."""
    reference = sqlite3.connect(":memory:")
    try:
        reference.executescript((SCHEMA_DIR / "layer1b.sql").read_text(encoding="utf-8"))
        return _schema_shape(reference)
    finally:
        reference.close()


def _layer1b_incompatible(problems: list[str]) -> RuntimeError:
    return RuntimeError(
        "layer1b schema is incompatible with A2; no rows were changed. "
        "Use a fresh L1b database path and rebuild it from L1a. "
        f"Mismatch: {', '.join(sorted(problems))}"
    )


def assert_layer1b_schema(db_path: Path | str) -> None:
    """Inspect an existing L1b file read-only before anything can write to it.

    L1b has no ALTER migrations by design, and ``CREATE TABLE IF NOT EXISTS``
    cannot reshape an existing table, so an unrecognised database has to be
    rejected untouched rather than opened and half-used.  The probe is a
    ``mode=ro`` URI connection taken before the parent directory, the WAL
    pragma, the DDL, or any journal sidecar exists, so a rejected file and its
    directory are left byte-identical.
    """
    path = Path(db_path)
    if not path.exists() or not path.stat().st_size:
        return
    try:
        probe = sqlite3.connect(sqlite_uri(path, mode="ro"), uri=True)
    except sqlite3.Error as error:
        raise _layer1b_incompatible([f"{path.name} is not readable"]) from error
    try:
        actual = _schema_shape(probe)
    except sqlite3.DatabaseError as error:
        raise _layer1b_incompatible([f"{path.name} is not a SQLite database"]) from error
    finally:
        probe.close()
    reference = _layer1b_reference_shape()
    problems = [f"{table} missing" for table in set(reference) - set(actual)]
    problems += [f"{table} unexpected" for table in set(actual) - set(reference)]
    problems += [
        f"{table} shape"
        for table in set(reference) & set(actual)
        if actual[table] != reference[table]
    ]
    if problems:
        raise _layer1b_incompatible(problems)


def open_layer1b(db_path: Path | str) -> sqlite3.Connection:
    """Connect to layer1b.db with its schema applied.

    An existing nonempty file is validated read-only first, so an incompatible
    database is refused before any mutation.  URI mode stays on for the
    returned connection because ``attached_layer1a`` pins L1a to ``mode=ro``.
    """
    assert_layer1b_schema(db_path)
    conn = connect(db_path, uri=True)
    apply_schema(conn, "layer1b.sql")
    return conn


def connect_layer1b_readonly(db_path: Path | str) -> sqlite3.Connection:
    """Open a read-only transaction that includes committed WAL content."""
    path = Path(db_path)
    if not path.is_file():
        raise FileNotFoundError(path)
    before = path.stat()
    uri = sqlite_uri(path, mode="ro")
    immutable = not Path(f"{path}-wal").exists()
    if immutable:
        uri = f"{uri}&immutable=1"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("BEGIN")
        conn.execute("PRAGMA schema_version").fetchone()
    except BaseException:
        conn.close()
        raise
    after = path.stat()
    changed = (
        before.st_dev,
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
    ) != (
        after.st_dev,
        after.st_ino,
        after.st_size,
        after.st_mtime_ns,
    )
    if immutable and (Path(f"{path}-wal").exists() or changed):
        conn.close()
        conn = sqlite3.connect(sqlite_uri(path, mode="ro"), uri=True)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("BEGIN")
            conn.execute("PRAGMA schema_version").fetchone()
        except BaseException:
            conn.close()
            raise
    return conn


def open_layer2a(db_path: Path | str) -> sqlite3.Connection:
    """Open a fresh or exact current-snapshot Layer 2a database."""
    path = Path(db_path)
    if path.exists():
        probe = sqlite3.connect(sqlite_uri(path, mode="ro"), uri=True)
        try:
            assert_layer2a_schema(probe)
        finally:
            probe.close()
    conn = connect(db_path)
    try:
        apply_schema(conn, "layer2a.sql")
        assert_layer2a_schema(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def assert_layer2a_schema(conn: sqlite3.Connection) -> None:
    """Reject every partial, hybrid, prefixed, or historical L2a schema."""
    actual = _schema_shape(conn)
    reference_conn = sqlite3.connect(":memory:")
    try:
        reference_conn.executescript(
            (SCHEMA_DIR / "layer2a.sql").read_text(encoding="utf-8")
        )
        reference = _schema_shape(reference_conn)
        reference_sql = {
            name: " ".join(
                str(
                    reference_conn.execute(
                        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
                        (name,),
                    ).fetchone()[0]
                ).split()
            )
            for name in reference
        }
    finally:
        reference_conn.close()
    actual_tables = set(actual)
    problems: list[str] = []
    expected_tables = set(reference)
    if actual_tables != expected_tables:
        problems.append(
            f"tables expected={sorted(expected_tables)} actual={sorted(actual_tables)}"
        )
    for table in sorted(expected_tables & actual_tables):
        if actual.get(table) != reference.get(table):
            problems.append(f"{table} shape")
        actual_row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
            (table,),
        ).fetchone()
        actual_sql = "" if actual_row is None else " ".join(str(actual_row[0]).split())
        if actual_sql != reference_sql[table]:
            problems.append(f"{table} constraints")
    if problems:
        raise RuntimeError(
            "layer2a schema is incompatible; use a fresh database path. " + "; ".join(problems)
        )


def assert_layer1b_a2_schema(conn: sqlite3.Connection) -> None:
    """Fail before mutation unless the open DB matches the shipped L1b DDL."""
    actual = _schema_shape(conn)
    reference = _layer1b_reference_shape()
    problems = [f"{table} missing" for table in set(reference) - set(actual)]
    problems += [f"{table} unexpected" for table in set(actual) - set(reference)]
    problems += [
        f"{table} shape"
        for table in set(reference) & set(actual)
        if actual[table] != reference[table]
    ]
    if problems:
        raise _layer1b_incompatible(problems)
