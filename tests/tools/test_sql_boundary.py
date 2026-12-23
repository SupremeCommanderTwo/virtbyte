"""
Only repositories write SQL: the other layers must not build queries.

Services and workers may import the session type, and nothing else from SQLAlchemy.
Routes, schemas and domain rules import none of it.
"""

import ast
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2] / "packages/backend/src/virtbyte_backend"
SESSION_ONLY = ("sqlalchemy.ext.asyncio",)
SESSION_USERS = ["services", "workers"]


def sqlalchemy_imports(path: Path) -> list[str]:
    """
    Return the SQLAlchemy modules a file imports.

    :param path: the Python file.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = [alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names]
    names += [node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
    return [name for name in names if name == "sqlalchemy" or name.startswith("sqlalchemy.")]


@pytest.mark.parametrize("layer", ["domain", "schemas", "routes"])
def test_routes_schemas_and_domain_rules_do_not_import_sqlalchemy(layer: str) -> None:
    offenders = [
        f"{path.relative_to(BACKEND)}: {module}"
        for path in sorted((BACKEND / layer).rglob("*.py"))
        for module in sqlalchemy_imports(path)
    ]

    assert offenders == []


@pytest.mark.parametrize("layer", SESSION_USERS)
def test_services_and_workers_only_import_the_session_type(layer: str) -> None:
    offenders = [
        f"{path.relative_to(BACKEND)}: {module}"
        for path in sorted((BACKEND / layer).rglob("*.py"))
        for module in sqlalchemy_imports(path)
        if module not in SESSION_ONLY
    ]

    assert offenders == []


def test_the_check_sees_a_sqlalchemy_import(tmp_path: Path) -> None:
    module = tmp_path / "x.py"
    module.write_text("from sqlalchemy import select\n")

    assert sqlalchemy_imports(module) == ["sqlalchemy"]
