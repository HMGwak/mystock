from pathlib import Path

PROJECT_ROOT = Path(__file__).parents[1]
PACKAGE_ROOT = PROJECT_ROOT / "mystock"


def test_layer_packages_have_flat_public_layout() -> None:
    expected_paths = (
        PACKAGE_ROOT / "l1a",
        PACKAGE_ROOT / "l1b",
        PACKAGE_ROOT / "l2a",
        PACKAGE_ROOT / "manage",
        PACKAGE_ROOT / "cli.py",
    )
    obsolete_paths = (
        PACKAGE_ROOT / "db",
        PACKAGE_ROOT / "presentation",
    )

    assert all(path.exists() for path in expected_paths)
    assert all(not path.exists() for path in obsolete_paths)


def test_data_layout_remains_unchanged() -> None:
    data_root = PROJECT_ROOT / "data"

    assert (data_root / "db").is_dir()
    assert (data_root / "l1_raw" / "dart").is_dir()
    assert (data_root / "l1_raw" / "market" / "krx_openapi").is_dir()
    assert (data_root / "logs").is_dir()
