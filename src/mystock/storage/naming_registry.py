"""Canonical metric names: JSON is the single source of truth.

SSOT file: ``src/mystock/storage/ref/canonical_metrics.json`` (git-tracked).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Final, NamedTuple

_REF_DIR: Final = Path(__file__).resolve().parent / "ref"
DEFAULT_JSON_PATH: Final = _REF_DIR / "canonical_metrics.json"

REGISTRY_VERSION: Final = "1"


class RegistryRow(NamedTuple):
    """One canonical metric. ``None`` mirrors a JSON null."""

    code: str
    kind: str  # 'account' | 'indicator' | 'both'
    name_ko: str
    name_en: str
    aka: str
    statement_kind: str | None
    unit: str | None
    layer: str = "l2a"  # 'l2a' | 'l2b'


def _load_json(path: Path = DEFAULT_JSON_PATH) -> tuple[RegistryRow, ...]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    version = str(raw.get("version", ""))
    if version != REGISTRY_VERSION:
        raise RuntimeError(
            f"canonical_metrics.json version {version!r} != {REGISTRY_VERSION!r}"
        )
    rows: list[RegistryRow] = []
    for item in raw["metrics"]:
        rows.append(
            RegistryRow(
                code=item["code"],
                kind=item["kind"],
                name_ko=item["name_ko"],
                name_en=item["name_en"],
                aka=item.get("aka") or "",
                statement_kind=item.get("statement_kind"),
                unit=item.get("unit"),
                layer=item.get("layer") or "l2a",
            )
        )
    return tuple(rows)


# Module-level freeze: import-time load of the package JSON.
CANONICAL_REGISTRY: Final[tuple[RegistryRow, ...]] = _load_json()


def load_registry() -> tuple[RegistryRow, ...]:
    """Return the canonical registry (JSON SSOT)."""
    return CANONICAL_REGISTRY
