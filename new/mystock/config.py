"""Settings for the Layer 1 rebuild.

Keys come from the project ``.env`` (``KRX_API_KEY``, ``DART_API_KEY``) and are
``SecretStr`` so they never surface in repr/log output. Paths all derive from
``data_root``; setting ``DATA_ROOT`` cascades to every unset path.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA_ROOT = PROJECT_ROOT / "data"


class Settings(BaseSettings):
    """Runtime configuration for ingestion and the Layer 1 databases."""

    model_config = SettingsConfigDict(env_file=PROJECT_ROOT / ".env", extra="ignore")

    krx_api_key: SecretStr | None = None
    dart_api_key: SecretStr | None = None
    dart_api_key_2: SecretStr | None = None  # fallback once dart_api_key hits its daily quota

    data_root: Path = DEFAULT_DATA_ROOT
    layer1a_db: Path = DEFAULT_DATA_ROOT / "db" / "layer1a.db"
    layer1b_db: Path = DEFAULT_DATA_ROOT / "db" / "layer1b.db"
    layer2a_db: Path = DEFAULT_DATA_ROOT / "db" / "layer2a.db"
    layer1b_next_db: Path = DEFAULT_DATA_ROOT / "db" / "layer1b.next.db"
    layer2a_next_db: Path = DEFAULT_DATA_ROOT / "db" / "layer2a.next.db"
    logs_dir: Path = DEFAULT_DATA_ROOT / "logs"
    legacy_dir: Path = DEFAULT_DATA_ROOT / "legacy"
    raw_dir: Path = DEFAULT_DATA_ROOT / "l1_raw"
    krx_raw_dir: Path = DEFAULT_DATA_ROOT / "l1_raw" / "market" / "krx_openapi"
    dart_raw_dir: Path = DEFAULT_DATA_ROOT / "l1_raw" / "dart"

    @model_validator(mode="before")
    @classmethod
    def _derive_paths(cls, values: Any) -> Any:
        """Fill unset paths from data_root so a DATA_ROOT override cascades."""
        if not isinstance(values, dict):
            return values
        data_root = Path(values.get("data_root") or DEFAULT_DATA_ROOT)
        values.setdefault("layer1a_db", data_root / "db" / "layer1a.db")
        values.setdefault("layer1b_db", data_root / "db" / "layer1b.db")
        values.setdefault("layer2a_db", data_root / "db" / "layer2a.db")
        values.setdefault("layer1b_next_db", data_root / "db" / "layer1b.next.db")
        values.setdefault("layer2a_next_db", data_root / "db" / "layer2a.next.db")
        values.setdefault("logs_dir", data_root / "logs")
        values.setdefault("legacy_dir", data_root / "legacy")
        raw_dir = Path(values.get("raw_dir") or data_root / "l1_raw")
        values.setdefault("raw_dir", raw_dir)
        # Same layout as the existing tree, so the 7,730 already-downloaded
        # files are reusable without re-fetching.
        values.setdefault("krx_raw_dir", raw_dir / "market" / "krx_openapi")
        values.setdefault("dart_raw_dir", raw_dir / "dart")
        return values
