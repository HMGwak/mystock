"""Public package layout for source-specific ingestion code."""

import importlib.util

from mystock.db.ingestion import dart, krx
from mystock.db.ingestion.dart import client as dart_client
from mystock.db.ingestion.dart import collector as dart_collector
from mystock.db.ingestion.dart import normalize as dart_normalize
from mystock.db.ingestion.krx import client as krx_client
from mystock.db.ingestion.krx import collector as krx_collector
from mystock.db.ingestion.krx import normalize as krx_normalize


def test_source_packages_expose_responsibility_modules() -> None:
    assert dart.DartClient is dart_client.DartClient
    assert dart.bootstrap_dart is dart_collector.bootstrap_dart
    assert hasattr(dart_normalize, "normalize_fnltt_singl_acnt_all")

    assert krx.KrxOpenApiClient is krx_client.KrxOpenApiClient
    assert krx_collector.normalize_krx_bydd is krx_normalize.normalize_krx_bydd
    assert krx.backfill_bydd is krx_collector.backfill_bydd
    assert krx_client.persist_krx_fetch is krx.persist_krx_fetch


def test_legacy_ingestion_module_names_are_removed() -> None:
    legacy_modules = (
        "mystock.ingestion.service",
        "mystock.ingestion.normalize_dart",
        "mystock.ingestion.krx_openapi",
        "mystock.ingestion.normalize_krx",
        "mystock.ingestion.dart.repository",
        "mystock.ingestion.krx.repository",
        "mystock.ingestion",
        "mystock.storage",
        "mystock.indicators",
        "mystock.storage.naming_registry",
    )
    for module in legacy_modules:
        # find_spec raises (rather than returning None) when an ancestor
        # package is itself missing - both outcomes mean "not importable".
        try:
            spec = importlib.util.find_spec(module)
        except ModuleNotFoundError:
            spec = None
        assert spec is None, module
