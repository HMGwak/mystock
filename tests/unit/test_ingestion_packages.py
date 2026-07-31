"""Public package layout for source-specific ingestion code."""

import importlib.util

from mystock.ingestion import dart, krx
from mystock.ingestion.dart import client as dart_client
from mystock.ingestion.dart import collector as dart_collector
from mystock.ingestion.dart import normalize as dart_normalize
from mystock.ingestion.dart import repository as dart_repository
from mystock.ingestion.krx import client as krx_client
from mystock.ingestion.krx import collector as krx_collector
from mystock.ingestion.krx import normalize as krx_normalize
from mystock.ingestion.krx import repository as krx_repository


def test_source_packages_expose_responsibility_modules() -> None:
    assert dart.DartClient is dart_client.DartClient
    assert dart.bootstrap_dart is dart_collector.bootstrap_dart
    assert dart_repository.RawFileStore is dart.RawFileStore
    assert hasattr(dart_normalize, "normalize_fnltt_singl_acnt_all")

    assert krx.KrxOpenApiClient is krx_client.KrxOpenApiClient
    assert krx_collector.normalize_krx_bydd is krx_normalize.normalize_krx_bydd
    assert krx_repository.persist_krx_fetch is krx.persist_krx_fetch


def test_legacy_ingestion_module_names_are_removed() -> None:
    legacy_modules = (
        "mystock.ingestion.service",
        "mystock.ingestion.normalize_dart",
        "mystock.ingestion.krx_openapi",
        "mystock.ingestion.normalize_krx",
    )
    assert all(importlib.util.find_spec(module) is None for module in legacy_modules)
