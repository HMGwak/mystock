"""Layer 1a -> Layer 1b: no API calls, idempotent.

Each module attaches layer1a.db onto an open layer1b.db connection and
writes with plain SQL INSERT ... SELECT ... ON CONFLICT DO UPDATE, so
rerunning a derive step reproduces the same rows rather than accumulating
duplicates. Layer 1a is only ever read.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from mystock.db.storage.connection import sqlite_uri


@contextmanager
def attached_layer1a(l1b_conn: sqlite3.Connection, layer1a_db_path: Path | str) -> Iterator[None]:
    """ATTACH layer1a.db onto ``l1b_conn`` as schema ``l1a`` for the duration
    of the block, so a derive step can INSERT ... SELECT across both
    databases in one statement instead of round-tripping rows through
    Python.

    The attachment is a ``mode=ro`` URI, so "Layer 1a is only ever read" is
    enforced by SQLite itself rather than by convention: a write aimed at
    ``l1a.*`` fails at the engine, not in review."""
    already_attached = any(row["name"] == "l1a" for row in l1b_conn.execute("PRAGMA database_list"))
    if already_attached:
        yield
        return
    l1b_conn.execute("ATTACH DATABASE ? AS l1a", (sqlite_uri(layer1a_db_path, mode="ro"),))
    try:
        yield
    finally:
        l1b_conn.execute("DETACH DATABASE l1a")


@contextmanager
def l1b_write_transaction(l1b_conn: sqlite3.Connection, *, commit: bool) -> Iterator[None]:
    """Use a local commit for one derive, or an enclosing build transaction."""
    if commit:
        with l1b_conn:
            yield
    else:
        yield
