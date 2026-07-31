"""Application settings (pydantic-settings).

Secrets: ``dart_api_key`` is a SecretStr loaded from the project ``.env``
(``DART_API_KEY=...``). It never appears in ``repr``/``str`` output; access it
only via ``settings.dart_api_key.get_secret_value()`` at the DART client
boundary, and never log or persist the value.

Paths: every path field defaults into the project ``data/`` tree. Setting
``data_root`` (env ``DATA_ROOT``) cascades to all unset path fields; each path
can also be overridden individually (``DB_PATH``, ``L1_RAW_DIR``, ...).
"""

from pathlib import Path
from typing import Any

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA_ROOT = PROJECT_ROOT / "data"

# L1 raw-file directories, as paths relative to l1_raw_dir (see plan folder tree).
_L1_DIRS: tuple[tuple[str, Path], ...] = (
    ("l1_dart_corplist_dir", Path("dart/corplist")),
    ("l1_dart_financials_dir", Path("dart/financials")),
    ("l1_dart_filings_dir", Path("dart/filings")),
    ("l1_dart_company_dir", Path("dart/company")),
    ("l1_market_snapshots_dir", Path("market/snapshots")),
    ("l1_market_ohlcv_dir", Path("market/ohlcv")),
    ("l1_market_krx_openapi_dir", Path("market/krx_openapi")),
)


class Settings(BaseSettings):
    """Runtime configuration.

    Environment variables are the upper-cased field names (no prefix);
    ``DART_API_KEY`` comes from the project .env. Path fields without an
    explicit value are derived from ``data_root`` by ``_derive_paths``.
    """

    model_config = SettingsConfigDict(env_file=PROJECT_ROOT / ".env", extra="ignore")

    dart_api_key: SecretStr
    krx_api_key: SecretStr | None = None  # KRX OpenAPI (optional; official key, env KRX_API_KEY)
    daily_api_budget: int = 19_500  # DART hard limit is 20k/day; keep headroom

    data_root: Path = DEFAULT_DATA_ROOT
    db_path: Path
    l1_raw_dir: Path
    l1_dart_corplist_dir: Path
    l1_dart_financials_dir: Path
    l1_dart_filings_dir: Path
    l1_dart_company_dir: Path
    l1_market_snapshots_dir: Path
    l1_market_ohlcv_dir: Path
    l1_market_krx_openapi_dir: Path

    @model_validator(mode="before")
    @classmethod
    def _derive_paths(cls, values: Any) -> Any:
        """Fill unset path fields from data_root so a DATA_ROOT override cascades."""
        if not isinstance(values, dict):
            return values
        data_root = Path(values.get("data_root") or DEFAULT_DATA_ROOT)
        values.setdefault("db_path", data_root / "db" / "mystock.db")
        l1_raw = Path(values.get("l1_raw_dir") or data_root / "l1_raw")
        values.setdefault("l1_raw_dir", l1_raw)
        for field_name, relative in _L1_DIRS:
            values.setdefault(field_name, l1_raw / relative)
        return values

    @field_validator("dart_api_key")
    @classmethod
    def _key_not_empty(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("DART_API_KEY must be a non-empty string")
        return value
