"""Failing-first contracts for promoting the active project to repository root."""

from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path
from typing import NotRequired, TypedDict, cast

from mystock.config import DEFAULT_DATA_ROOT, Settings
from mystock.config import PROJECT_ROOT as CONFIG_PROJECT_ROOT

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _repository_root() -> Path:
    test_path = Path(__file__).resolve()
    for candidate in (test_path, *test_path.parents):
        if (candidate / ".git").is_dir():
            return candidate
    raise AssertionError("test file is not inside the Git worktree")


REPOSITORY_ROOT = _repository_root()


def _assert_inside_project(path: Path, project_root: Path = REPOSITORY_ROOT) -> None:
    resolved_path = path.resolve()
    resolved_root = project_root.resolve()
    assert resolved_path.is_relative_to(resolved_root), (
        f"{resolved_path} escapes project root {resolved_root}"
    )


def _configured_project_root(config_path: Path) -> Path:
    tree = ast.parse(config_path.read_text(encoding="utf-8"), filename=str(config_path))
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        assigns_project_root = any(
            isinstance(target, ast.Name) and target.id == "PROJECT_ROOT" for target in node.targets
        )
        if not assigns_project_root:
            continue
        value = node.value
        if isinstance(value, ast.Subscript) and isinstance(value.slice, ast.Constant):
            if isinstance(value.slice.value, int):
                return config_path.parents[value.slice.value]
    raise AssertionError("PROJECT_ROOT must be a static parent of mystock/config.py")


class _WheelMetadata(TypedDict):
    packages: list[str]
    artifacts: NotRequired[list[str]]


def test_project_root_contains_flat_package() -> None:
    assert PROJECT_ROOT == REPOSITORY_ROOT, (
        f"active tests are nested under {PROJECT_ROOT}; expected repository root {REPOSITORY_ROOT}"
    )
    assert (PROJECT_ROOT / "mystock" / "__init__.py").is_file()


def test_default_data_and_env_stay_inside_project_root() -> None:
    configured_root = _configured_project_root(PROJECT_ROOT / "mystock" / "config.py")
    assert configured_root == PROJECT_ROOT, (
        f"config resolves PROJECT_ROOT to {configured_root}, not active project root {PROJECT_ROOT}"
    )
    settings = Settings()
    env_file_value = Settings.model_config.get("env_file")
    assert isinstance(env_file_value, (str, Path))
    configured_env_file = Path(env_file_value)
    assert CONFIG_PROJECT_ROOT == PROJECT_ROOT
    assert DEFAULT_DATA_ROOT == PROJECT_ROOT / "data"
    assert settings.data_root == DEFAULT_DATA_ROOT
    assert configured_env_file == PROJECT_ROOT / ".env"
    _assert_inside_project(DEFAULT_DATA_ROOT, PROJECT_ROOT)
    _assert_inside_project(configured_env_file, PROJECT_ROOT)


def test_build_metadata_uses_flat_package() -> None:
    metadata_path = PROJECT_ROOT / "pyproject.toml"
    assert metadata_path.parent == REPOSITORY_ROOT, (
        f"active build metadata remains nested under {metadata_path.parent}"
    )
    metadata = cast(dict[str, object], tomllib.loads(metadata_path.read_text(encoding="utf-8")))
    tool = cast(dict[str, object], metadata["tool"])
    hatch = cast(dict[str, object], tool["hatch"])
    build = cast(dict[str, object], hatch["build"])
    targets = cast(dict[str, object], build["targets"])
    wheel = cast(_WheelMetadata, targets["wheel"])
    assert wheel["packages"] == ["mystock"]
    package_inputs = [*wheel["packages"], *wheel.get("artifacts", [])]
    forbidden_runtime_parts = {
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".venv",
        "__pycache__",
    }
    assert not {
        part
        for package_input in package_inputs
        for part in Path(package_input).parts
        if part in forbidden_runtime_parts
    }


def test_active_instructions_do_not_require_new_directory() -> None:
    active_text = [
        REPOSITORY_ROOT / "README.md",
        REPOSITORY_ROOT / "AGENTS.md",
        REPOSITORY_ROOT / "CLAUDE.md",
        *sorted((REPOSITORY_ROOT / "docs").glob("*.md")),
        *sorted((REPOSITORY_ROOT / ".notes").glob("*.md")),
        PROJECT_ROOT / "pyproject.toml",
    ]
    forbidden = re.compile(
        "|".join(
            (
                r"\bcd\s+new(?:[/\s]|$)",
                r"\bnew/mystock\b",
                r"\bnew/tests\b",
                r"^(?=[^\n]*(?:pytest|ruff\s+check))[^\n]*\bnew/",
                r"(?i:\bactive (?:code|project) root:\s*`?new/)",
                r"(?i:`?new/`?\s+(?:remains|as)\b[^\n]*\bactive\b)",
                r"현행 코드:\s*`?new/",
            )
        ),
        flags=re.MULTILINE,
    )
    violations: list[str] = []
    for path in active_text:
        for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if forbidden.search(line):
                relative_path = path.relative_to(REPOSITORY_ROOT)
                violations.append(f"{relative_path}:{line_number}:{line.strip()}")
    assert violations == []
