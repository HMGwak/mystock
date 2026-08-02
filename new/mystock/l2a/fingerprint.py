"""Deterministic fingerprints for L1b inputs and provenance."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from typing import Any


def fingerprint(value: Any) -> str:
    blob = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def row_dict(row: Any) -> dict[str, Any]:
    return {str(key): row[key] for key in row.keys()}


def rows_fingerprint(rows: Iterable[Any]) -> str:
    return fingerprint([row_dict(row) for row in rows])
