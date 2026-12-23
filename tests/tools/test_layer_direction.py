"""
The layers of the backend and the agent depend in one direction: routes -> services -> repositories.

In the backend every layer may use schemas, which import no service, repository or route, so a service can
take and return them without an import cycle. The agent has no schemas: its wire models are the contracts.
"""

import ast
from pathlib import Path

import pytest

PACKAGES = Path(__file__).resolve().parents[2] / "packages"

# (package, layer) -> the layers of that package it must not import
FORBIDDEN = {
    ("backend", "schemas"): ("services", "repositories", "routes", "workers"),
    ("backend", "domain"): ("services", "repositories", "routes", "workers", "schemas"),
    ("backend", "repositories"): ("services", "routes", "workers", "schemas"),
    ("backend", "services"): ("routes",),
    ("agent", "domain"): ("services", "repositories", "routes", "integrations"),
    ("agent", "repositories"): ("services", "routes"),
    ("agent", "integrations"): ("services", "routes"),
    ("agent", "services"): ("routes",),
}

# The modules of ``virtbyte_backend.dependencies``, each with the sibling modules it may import.
DEPENDENCY_ORDER = {
    "state": set(),
    "session": {"state"},
    "services": {"state", "session"},
    "auth": {"state", "services"},
}


def package_imports(path: Path, prefix: str) -> set[str]:
    """
    Return the modules of one package a file imports, without the package prefix.

    :param path: the Python file.
    :param prefix: the package's import prefix, such as ``virtbyte_backend.``.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
    modules |= {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    return {module.removeprefix(prefix) for module in modules if module.startswith(prefix)}


@pytest.mark.parametrize(("package", "layer"), sorted(FORBIDDEN))
def test_a_layer_does_not_import_the_layers_above_it(package: str, layer: str) -> None:
    prefix = f"virtbyte_{package}."
    source = PACKAGES / package / "src" / f"virtbyte_{package}" / layer
    violations = [
        f"{path.relative_to(source)} imports {module}"
        for path in sorted(source.rglob("*.py"))
        for module in sorted(package_imports(path, prefix))
        if module.split(".")[0] in FORBIDDEN[package, layer]
    ]

    assert violations == []


def test_the_check_sees_a_backend_import(tmp_path: Path) -> None:
    module = tmp_path / "x.py"
    module.write_text("from virtbyte_backend.services.compute import ComputeService\n")

    assert package_imports(module, "virtbyte_backend.") == {"services.compute"}


@pytest.mark.parametrize("module", sorted(DEPENDENCY_ORDER))
def test_a_dependency_module_imports_only_the_ones_before_it(module: str) -> None:
    dependencies_dir = PACKAGES / "backend" / "src" / "virtbyte_backend" / "dependencies"
    file_path = dependencies_dir / f"{module}.py"
    paths = [file_path] if file_path.exists() else sorted((dependencies_dir / module).rglob("*.py"))
    siblings = {
        name.split(".")[1]
        for path in paths
        for name in package_imports(path, "virtbyte_backend.")
        if name.startswith("dependencies.")
    } - {module}

    assert paths, f"missing dependency module or package: {module}"
    assert siblings <= DEPENDENCY_ORDER[module]
