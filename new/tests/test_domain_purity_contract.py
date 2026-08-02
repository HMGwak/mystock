import ast
from pathlib import Path

import pytest

DOMAIN_ROOT = Path(__file__).parents[1] / "mystock" / "domain"
FORMULA_ROOT = Path(__file__).parents[1] / "mystock" / "l2a" / "formulas"
FORBIDDEN_MODULES = {
    "sqlite3",
    "pathlib",
    "httpx",
    "requests",
    "urllib",
    "os",
    "time",
    "importlib",
}


def _is_forbidden_module(module: str) -> bool:
    top_level = module.split(".", 1)[0]
    return top_level in FORBIDDEN_MODULES or module.startswith(("mystock.db", "mystock.l2a"))


def _find_violations(tree: ast.AST, filename: str = "<source>") -> list[str]:
    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _is_forbidden_module(alias.name):
                    violations.append(f"{filename}:{node.lineno}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                violations.append(f"{filename}:{node.lineno}: relative import")
            elif _is_forbidden_module(node.module or ""):
                violations.append(f"{filename}:{node.lineno}: from {node.module} import ...")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id == "open":
                violations.append(f"{filename}:{node.lineno}: open()")
            if isinstance(node.func, ast.Attribute) and node.func.attr == "connect":
                violations.append(f"{filename}:{node.lineno}: .connect()")
            if isinstance(node.func, ast.Attribute):
                dotted = ast.unparse(node.func)
                if dotted in {"datetime.now", "date.today", "time.time"}:
                    violations.append(f"{filename}:{node.lineno}: {dotted}()")
    return violations


def test_domain_modules_are_pure() -> None:
    violations: list[str] = []
    for path in sorted(DOMAIN_ROOT.glob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        violations.extend(_find_violations(tree, path.name))
    assert violations == []


def test_l2a_formula_modules_are_pure() -> None:
    violations: list[str] = []
    for path in sorted(FORMULA_ROOT.glob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        violations.extend(_find_violations(tree, path.name))
    assert violations == []


@pytest.mark.parametrize(
    "source",
    ["import urllib.parse", "import os.path", "from ..db import value"],
)
def test_purity_checker_detects_forbidden_import_shapes(source: str) -> None:
    violations = _find_violations(ast.parse(source))
    assert violations
