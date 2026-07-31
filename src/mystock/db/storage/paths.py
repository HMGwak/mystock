"""DATA_ROOT-relative path portability for stored raw-file references.

Raw-file paths recorded in the DB are made portable by storing them relative
to ``data_root`` when possible, so the ``data/`` tree can move across
machines/checkouts without invalidating stored references.
"""

from pathlib import Path


def stored_path_text(path: Path, data_root: Path | None) -> str:
    """Serialize a raw-file path for DB storage.

    Paths under ``data_root`` are stored RELATIVE (portable - the data/ tree
    can move across machines/checkouts); anything else is stored as-is.
    """
    path = Path(path)
    if data_root is not None:
        try:
            return str(path.relative_to(data_root))
        except ValueError:
            pass
    return str(path)


def resolve_stored_path(stored: Path, data_root: Path | None) -> Path:
    """Resolve a DB-stored raw-file path for reading.

    Absolute paths (legacy rows, or rows written without a data_root) are
    used as-is; relative paths resolve against ``data_root``.
    """
    stored = Path(stored)
    if stored.is_absolute() or data_root is None:
        return stored
    return data_root / stored
