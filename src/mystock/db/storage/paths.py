"""DATA_ROOT-relative path portability for stored raw-file references.

Raw-file paths recorded in the DB are made portable by storing them relative
to ``data_root`` when possible, so the ``data/`` tree can move across
machines/checkouts without invalidating stored references.
"""

from pathlib import Path


def stored_path_text(path: Path, data_root: Path | None) -> str:
    """Serialize a raw-file path for DB storage. Relative-only.

    Paths under ``data_root`` are stored RELATIVE to it; a path that is already
    relative is stored as-is. An absolute path that does not live under
    ``data_root`` cannot be recorded portably, so it is REJECTED rather than
    silently stored absolute - an absolute row breaks the moment the data/ tree
    or the checkout moves to another machine.
    """
    path = Path(path)
    if data_root is None:
        # No basis to relativize. Every production call site passes
        # settings.data_root; this branch exists for tests that build a store
        # against a throwaway DB.
        return str(path)
    try:
        return str(path.relative_to(data_root))
    except ValueError:
        pass
    if path.is_absolute():
        raise ValueError(
            f"raw-file path must live under data_root to be stored portably: "
            f"{path} (data_root={data_root})"
        )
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
