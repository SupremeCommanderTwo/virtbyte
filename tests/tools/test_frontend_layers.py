"""
The frontend layers import downward only: pages -> components -> queries -> api -> lib.
A page imports no other page.

Only ``queries`` and ``api`` itself talk to the backend, so a page or a component never builds a request.
The generated types (``api/types``) are the one module every layer may import. The entry files
(``main``, ``App``, ``routes``) sit above all layers and are not checked.
"""

import re
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"
TYPES = "api/types"

# layer -> the layers it may import (its own is always allowed)
ALLOWED = {
    "lib": set(),
    "api": {"lib"},
    "queries": {"api", "lib"},
    "components": {"queries", "api", "lib"},
    "pages": {"components", "queries", "api", "lib"},
}
IMPORT = re.compile(r"""(?:from|import)\s*\(?\s*['"](\.[^'"]*)['"]""")
SUFFIXES = {".ts", ".tsx"}


def relative_imports(path: Path) -> set[Path]:
    """
    Return the files and folders a source file imports by relative path, resolved but without extension.

    :param path: the TypeScript file.
    """
    text = path.read_text(encoding="utf-8")
    return {(path.parent / target).resolve() for target in IMPORT.findall(text)}


def layer_of(path: Path, src: Path) -> str | None:
    """
    Return the layer a path belongs to, or ``None`` for the entry files and anything outside ``src``.

    :param path: a resolved path.
    :param src: the source root.
    """
    parts = path.relative_to(src).parts if path.is_relative_to(src) else ()
    return parts[0] if len(parts) > 1 and parts[0] in ALLOWED else None


def violations(layer: str, src: Path = SRC) -> list[str]:
    """
    List the imports of one layer that go somewhere it may not.

    :param layer: a key of ``ALLOWED``.
    :param src: the source root.
    """
    files = sorted(path for path in (src / layer).rglob("*") if path.suffix in SUFFIXES)
    return [
        f"{path.relative_to(src)} imports {target.relative_to(src)}"
        for path in files
        for target in sorted(relative_imports(path))
        if not permitted(layer, path, target, src)
    ]


def permitted(layer: str, importer: Path, target: Path, src: Path) -> bool:
    """
    Say whether a file of ``layer`` may import ``target``.

    :param layer: the importer's layer.
    :param importer: the importing file.
    :param target: the resolved import.
    :param src: the source root.
    """
    other = layer_of(target, src)
    if other is None or target.relative_to(src).as_posix() == TYPES:
        return True
    if other == layer == "pages":
        return target == importer.with_suffix("")
    return other == layer or other in ALLOWED[layer]


@pytest.mark.parametrize("layer", sorted(ALLOWED))
def test_a_layer_imports_only_the_layers_below_it(layer: str) -> None:
    assert violations(layer) == []


def test_only_the_api_layer_and_the_queries_import_the_generated_client() -> None:
    client = (SRC / "api" / "client").resolve()
    importers = {
        path.relative_to(SRC).parts[0]
        for path in SRC.rglob("*")
        if path.suffix in SUFFIXES and client in relative_imports(path)
    }

    assert importers <= {"api", "queries"}


def test_the_check_resolves_relative_imports(tmp_path: Path) -> None:
    module = tmp_path / "pages" / "X.tsx"
    module.parent.mkdir()
    module.write_text(
        "import { a } from '../queries/a'\nimport type { B } from \"./b\"\nimport x from 'react'\n"
        "const C = lazy(() => import('../components/C'))\n"
    )

    assert relative_imports(module) == {
        (tmp_path / "queries" / "a").resolve(),
        (tmp_path / "pages" / "b").resolve(),
        (tmp_path / "components" / "C").resolve(),
    }


def test_the_check_reports_each_kind_of_violation(tmp_path: Path) -> None:
    files = {
        "lib/a.ts": "import { x } from '../queries/q'",
        "api/b.ts": "import { x } from '../components/C'",
        "queries/q.ts": "import { x } from '../pages/P'",
        "components/C.tsx": "import { x } from '../pages/P'",
        "pages/P.tsx": "import { x } from './Other'\nimport type { T } from '../api/types'",
        "pages/Other.tsx": "import { x } from '../components/C'",
        "api/types.ts": "",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(text)

    found = {layer: violations(layer, tmp_path) for layer in ALLOWED}

    assert found == {
        "lib": ["lib/a.ts imports queries/q"],
        "api": ["api/b.ts imports components/C"],
        "queries": ["queries/q.ts imports pages/P"],
        "components": ["components/C.tsx imports pages/P"],
        "pages": ["pages/P.tsx imports pages/Other"],
    }
