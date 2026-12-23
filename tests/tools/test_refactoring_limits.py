"""
Structural refactoring limits for authored Python code.
"""

import ast
import json
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
MAX_PARAMETERS = 4
MAX_BLOCK_LINES = 15
FUNCTION_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef)
COMPOUND_TYPES = (
    ast.If,
    ast.For,
    ast.AsyncFor,
    ast.While,
    ast.With,
    ast.AsyncWith,
    ast.Try,
    ast.TryStar,
    ast.ExceptHandler,
    ast.match_case,
)
HTTP_DECORATORS = frozenset({"get", "post", "put", "patch", "delete", "head", "options", "websocket"})


def test_refactoring_limits() -> None:
    findings = _repository_findings()

    assert not findings, "structural violations:\n" + json.dumps(findings, indent=2)


def test_while_loops_have_a_reason() -> None:
    undocumented = [
        f"{path.relative_to(REPOSITORY_ROOT)}:{node.lineno}"
        for path in _source_files()
        for source in [path.read_text(encoding="utf-8")]
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.While) and not _has_reason(source.splitlines(), node.lineno, "while")
    ]

    assert not undocumented, "document the runtime termination condition of each while loop:\n" + "\n".join(
        undocumented
    )


def test_numeric_and_string_default_values_are_named() -> None:
    findings = []
    for path in _source_files():
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, FUNCTION_TYPES):
                continue

            defaults = [*node.args.defaults, *node.args.kw_defaults]
            for default in defaults:
                value = default.operand if isinstance(default, ast.UnaryOp) else default
                if isinstance(value, ast.Constant) and type(value.value) in (str, int, float):
                    findings.append(f"{path.relative_to(REPOSITORY_ROOT)}:{node.lineno} {node.name}")

    assert not findings, "name numeric and string defaults:\n" + "\n".join(findings)


def test_production_does_not_import_typing_cast() -> None:
    findings = []
    for path in _source_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        typing_names = {
            alias.asname or alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
            if alias.name == "typing"
        }
        for node in ast.walk(tree):
            if not isinstance(node, (ast.ImportFrom, ast.Attribute)):
                continue

            imported_cast = (
                isinstance(node, ast.ImportFrom)
                and node.module == "typing"
                and any(alias.name == "cast" for alias in node.names)
            )
            qualified_cast = (
                isinstance(node, ast.Attribute)
                and node.attr == "cast"
                and isinstance(node.value, ast.Name)
                and node.value.id in typing_names
            )
            if imported_cast or qualified_cast:
                findings.append(f"{path.relative_to(REPOSITORY_ROOT)}:{node.lineno}")

    assert not findings, "use actual type narrowing instead of typing.cast:\n" + "\n".join(findings)


def test_variadic_parameters_are_counted() -> None:
    function = ast.parse("def f(self, a, b, /, c, *args, d, **kwargs): pass").body[0]
    assert isinstance(function, ast.FunctionDef)
    assert _parameter_count(function) == 6


def test_nested_control_flow_is_measured() -> None:
    source = "def f():\n    if condition:\n" + "".join(f"        x = {i}\n" for i in range(16))
    findings = _findings(Path("example.py"), source)

    assert list(findings.values()) == [16]


def _source_files() -> Iterator[Path]:
    for directory in ("packages", "tools"):
        for path in sorted((REPOSITORY_ROOT / directory).rglob("*.py")):
            relative = path.relative_to(REPOSITORY_ROOT)
            if "tests" not in relative.parts and "migrations" not in relative.parts:
                yield path


def _repository_findings() -> dict[str, int]:
    return {
        key: value
        for path in _source_files()
        for key, value in _findings(path.relative_to(REPOSITORY_ROOT), path.read_text(encoding="utf-8")).items()
    }


def _findings(path: Path, source: str) -> dict[str, int]:
    findings: dict[str, int] = {}
    lines = source.splitlines()
    occurrences: Counter[str] = Counter()
    for node, scope in _scoped_nodes(ast.parse(source)):
        if isinstance(node, FUNCTION_TYPES):
            count = _parameter_count(node)
            if (
                count > MAX_PARAMETERS
                and not _framework_boundary(path, node)
                and not _has_reason(lines, node.lineno, "parameters")
            ):
                findings[f"{path}:{scope}:parameters"] = count

        if isinstance(node, COMPOUND_TYPES):
            for branch in ("body", "orelse", "finalbody"):
                suite = getattr(node, branch, [])
                if not suite:
                    continue

                key = f"{path}:{scope}:{type(node).__name__}.{branch}"
                occurrences[key] += 1
                count = _block_lines(lines, suite)
                if count <= MAX_BLOCK_LINES or _has_reason(lines, suite[0].lineno, "block"):
                    continue

                findings[f"{key}[{occurrences[key]}]"] = count

    return findings


def _scoped_nodes(node: ast.AST, scope: str = "<module>") -> Iterator[tuple[ast.AST, str]]:
    if isinstance(node, (ast.ClassDef, *FUNCTION_TYPES)):
        scope = node.name if scope == "<module>" else f"{scope}.{node.name}"

    yield node, scope
    for child in ast.iter_child_nodes(node):
        yield from _scoped_nodes(child, scope)


def _parameter_count(function: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    args = function.args
    named = [*args.posonlyargs, *args.args, *args.kwonlyargs]
    return (
        sum(arg.arg not in {"self", "cls"} for arg in named)
        + int(args.vararg is not None)
        + int(args.kwarg is not None)
    )


def _framework_boundary(path: Path, function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    if "routes" in path.parts:
        for decorator in function.decorator_list:
            if (
                isinstance(decorator, ast.Call)
                and isinstance(decorator.func, ast.Attribute)
                and decorator.func.attr in HTTP_DECORATORS
            ):
                return True

    if "dependencies" in path.parts or path.name == "dependencies.py":
        return any(
            isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Depends"
            for node in ast.walk(function.args)
        )

    return False


def _block_lines(lines: list[str], suite: list[ast.stmt]) -> int:
    end = suite[-1].end_lineno or suite[-1].lineno
    return sum(bool(line.strip()) and not line.lstrip().startswith("#") for line in lines[suite[0].lineno - 1 : end])


def _has_reason(lines: list[str], lineno: int, kind: str) -> bool:
    prefix = f"# layout-{kind}:"
    if lineno < 2:
        return False

    comment = lines[lineno - 2].strip()
    return comment.startswith(prefix) and bool(comment.removeprefix(prefix).strip())
