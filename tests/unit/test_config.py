"""Settings tests: .env loading, secret hygiene, path defaults.

The real DART_API_KEY is never printed or logged: assertions are shaped so a
failure cannot interpolate the key value into pytest output.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from mystock.config import PROJECT_ROOT, Settings


def _settings(**overrides: object) -> Settings:
    """Build Settings isolated from the real .env (explicit fake key)."""
    return Settings(_env_file=None, dart_api_key=SecretStr("test-only-key"), **overrides)  # type: ignore[arg-type]


def _subprocess_env_without_key() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k.upper() != "DART_API_KEY"}


def test_env_file_loads_key() -> None:
    """The project .env provides a non-empty DART_API_KEY (value never shown)."""
    settings = Settings()
    assert isinstance(settings.dart_api_key, SecretStr)
    assert len(settings.dart_api_key.get_secret_value().strip()) > 0


def test_missing_key_raises_validation_error() -> None:
    """Without DART_API_KEY in env and no .env, Settings() fails fast (subprocess)."""
    code = "from mystock.config import Settings; Settings(_env_file=None)"
    result = subprocess.run(
        [sys.executable, "-c", code],
        env=_subprocess_env_without_key(),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode != 0
    assert "ValidationError" in result.stderr


def test_empty_key_raises_validation_error() -> None:
    """An empty DART_API_KEY is rejected, both via env (subprocess) and directly."""
    code = "from mystock.config import Settings; Settings(_env_file=None)"
    env = _subprocess_env_without_key()
    env["DART_API_KEY"] = ""
    result = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode != 0
    assert "ValidationError" in result.stderr

    with pytest.raises(ValidationError):
        Settings(_env_file=None, dart_api_key=SecretStr(""))


def test_repr_and_str_hide_key() -> None:
    """repr()/str() of Settings must never contain the real key value."""
    settings = Settings()
    secret = settings.dart_api_key.get_secret_value()
    assert len(secret.strip()) > 0
    leaked = any(secret in text for text in (repr(settings), str(settings)))
    assert not leaked, "API key value leaked into Settings repr/str"
    assert "**********" in repr(settings)


def test_path_defaults_live_under_project_data() -> None:
    settings = _settings()
    assert settings.data_root == PROJECT_ROOT / "data"
    assert settings.db_path == settings.data_root / "db" / "mystock.db"
    assert settings.l1_raw_dir == settings.data_root / "l1_raw"
    assert settings.l1_dart_corplist_dir == settings.l1_raw_dir / "dart" / "corplist"
    assert settings.l1_dart_financials_dir == settings.l1_raw_dir / "dart" / "financials"
    assert settings.l1_dart_filings_dir == settings.l1_raw_dir / "dart" / "filings"
    assert settings.l1_dart_company_dir == settings.l1_raw_dir / "dart" / "company"
    assert settings.l1_market_snapshots_dir == settings.l1_raw_dir / "market" / "snapshots"
    assert settings.l1_market_ohlcv_dir == settings.l1_raw_dir / "market" / "ohlcv"
    assert settings.daily_api_budget == 19_500


def test_data_root_override_cascades(tmp_path: Path) -> None:
    settings = _settings(data_root=tmp_path)
    assert settings.data_root == tmp_path
    assert settings.db_path == tmp_path / "db" / "mystock.db"
    assert settings.l1_raw_dir == tmp_path / "l1_raw"
    assert settings.l1_dart_filings_dir == tmp_path / "l1_raw" / "dart" / "filings"
    assert settings.l1_market_ohlcv_dir == tmp_path / "l1_raw" / "market" / "ohlcv"


def test_explicit_path_override_wins(tmp_path: Path) -> None:
    custom_db = tmp_path / "elsewhere" / "custom.db"
    settings = _settings(data_root=tmp_path, db_path=custom_db)
    assert settings.db_path == custom_db
