"""
The packages of the workspace import each other in one direction only.
"""

import ast
from pathlib import Path

import pytest

PACKAGES = Path(__file__).resolve().parents[2] / "packages"

# package -> the packages it must not import; ``contracts`` is shared by all of them
FORBIDDEN = {
    "contracts": ("virtbyte_agent", "virtbyte_backend"),
    "agent": ("virtbyte_backend",),
    "backend": ("virtbyte_agent",),
}


@pytest.mark.parametrize("package", sorted(FORBIDDEN))
def test_package_does_not_import_the_packages_it_must_not_know(package: str) -> None:
    sources = sorted((PACKAGES / package / "src").rglob("*.py"))

    violations = [
        f"{path.relative_to(PACKAGES)} imports {module}"
        for path in sources
        for module in _imported_modules(path)
        if module.startswith(FORBIDDEN[package])
    ]

    assert violations == []


def _imported_modules(path: Path) -> set[str]:
    """
    Return the names of every module that ``path`` imports.
    """
    modules: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
        elif isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
    return modules
