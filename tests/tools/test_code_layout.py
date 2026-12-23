"""
Functions of the packages and tools follow layout, ordering, and size standards.
"""

import ast
from collections.abc import Iterator
from itertools import pairwise
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SOURCE_DIRECTORIES = ("packages", "tools")
BACKEND_ROOT = REPOSITORY_ROOT / "packages/backend/src/virtbyte_backend"
MAX_STATEMENTS_WITHOUT_BLANK_LINE = 5
MAX_BACKEND_MODULE_LINES = 400
MAX_IF_HEADER_LENGTH = 85
FUNCTION_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef)
COMPOUND_BLOCKS = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try, ast.Match)
# Test doubles shipped with the package follow the exemptions of tests.
TEST_DOUBLE_PACKAGES = ("tests",)
SIMPLE_BODY_ATTRIBUTES = ("body", "orelse", "finalbody")


def test_no_long_runs_of_statements_without_a_blank_line() -> None:
    too_long = [
        f"{path.relative_to(REPOSITORY_ROOT)}:{run[0].lineno} {len(run)} statements"
        for path in _source_files()
        for run in _runs(path.read_text(encoding="utf-8"))
        if len(run) > MAX_STATEMENTS_WITHOUT_BLANK_LINE
    ]

    assert not too_long, "split these with blank lines:\n" + "\n".join(too_long)


def test_backend_has_blank_line_after_compound_blocks() -> None:
    missing = [
        f"{path.relative_to(REPOSITORY_ROOT)}:{line} after {kind}"
        for path in _backend_files()
        for line, kind in _missing_blank_after_blocks(path.read_text(encoding="utf-8"))
    ]

    assert not missing, "add an empty line after these blocks:\n" + "\n".join(missing)


def test_backend_public_definitions_precede_private_helpers() -> None:
    violations = [
        f"{path.relative_to(REPOSITORY_ROOT)}:{line} {detail}"
        for path in _backend_files()
        for line, detail in _ordering_violations(path.read_text(encoding="utf-8"))
    ]

    assert not violations, "move private helpers below public definitions:\n" + "\n".join(violations)


def test_backend_module_constants_precede_functions() -> None:
    late = [
        f"{path.relative_to(REPOSITORY_ROOT)}:{line} {name}"
        for path in _backend_files()
        for line, name in _late_constants(path.read_text(encoding="utf-8"))
    ]

    assert not late, "move module constants above functions:\n" + "\n".join(late)


def test_backend_if_conditions_are_concise() -> None:
    long_ifs = [
        f"{path.relative_to(REPOSITORY_ROOT)}:{line} {preview}"
        for path in _backend_files()
        for line, preview in _long_if_conditions(path.read_text(encoding="utf-8"))
    ]

    assert not long_ifs, "extract long or compound if conditions into named booleans:\n" + "\n".join(long_ifs)


def test_backend_modules_stay_within_line_limit() -> None:
    oversized = [
        f"{path.relative_to(REPOSITORY_ROOT)} ({len(path.read_text(encoding='utf-8').splitlines())} lines)"
        for path in _backend_files()
        if "migrations/versions" not in path.as_posix()
        and len(path.read_text(encoding="utf-8").splitlines()) > MAX_BACKEND_MODULE_LINES
    ]

    assert not oversized, f"split modules exceeding {MAX_BACKEND_MODULE_LINES} lines:\n" + "\n".join(oversized)


def test_the_check_finds_a_long_run() -> None:
    source = "def f():\n" + "".join(f"    x{n} = {n}\n" for n in range(7))

    runs = list(_runs(source))

    assert [len(run) for run in runs] == [7]


def test_a_blank_line_ends_a_run() -> None:
    source = "def f():\n    a = 1\n    b = 2\n\n    c = 3\n    d = 4\n"

    runs = list(_runs(source))

    assert [len(run) for run in runs] == [2, 2]


def test_the_check_finds_missing_blank_line_after_block() -> None:
    source = "def f(x):\n    if x:\n        return 1\n    return 2\n"

    assert _missing_blank_after_blocks(source) == [(3, "If")]


def test_the_check_finds_public_after_private_helper() -> None:
    source = "def _helper():\n    pass\n\ndef public():\n    pass\n"

    assert _ordering_violations(source) == [(4, "public after _helper")]


def test_the_check_finds_late_constant() -> None:
    source = "def f():\n    pass\n\nLATE_CONST = 1\n"

    assert _late_constants(source) == [(4, "LATE_CONST")]


def test_the_check_finds_long_if_condition() -> None:
    source = "def f(a, b, c):\n    if a and b and c:\n        return 1\n"

    assert len(_long_if_conditions(source)) == 1


def _source_files() -> list[Path]:
    return sorted(
        path
        for directory in SOURCE_DIRECTORIES
        for path in (REPOSITORY_ROOT / directory).rglob("*.py")
        if not set(path.parts) & set(TEST_DOUBLE_PACKAGES)
    )


def _backend_files() -> list[Path]:
    return sorted(BACKEND_ROOT.rglob("*.py"))


def _runs(source: str) -> Iterator[list[ast.stmt]]:
    """
    Yield the runs of statements, in function bodies, with no blank line between.
    """
    lines = source.splitlines()
    for body in _function_bodies(ast.parse(source)):
        run: list[ast.stmt] = []
        for statement in _without_docstring(body):
            previous_line = lines[statement.lineno - 2]
            continues_run = bool(run) and previous_line.strip() != ""
            if not continues_run and run:
                yield run
                run = []
            run.append(statement)
        if run:
            yield run


def _function_bodies(tree: ast.AST) -> Iterator[list[ast.stmt]]:
    """
    Yield every statement list inside a function: its body and nested blocks.
    """
    for function in ast.walk(tree):
        if not isinstance(function, FUNCTION_TYPES):
            continue
        yield function.body
        for node in ast.walk(function):
            for attribute in SIMPLE_BODY_ATTRIBUTES:
                block = getattr(node, attribute, None)
                if isinstance(block, list) and block and block is not function.body:
                    yield [statement for statement in block if isinstance(statement, ast.stmt)]


def _without_docstring(body: list[ast.stmt]) -> list[ast.stmt]:
    first = body[0]
    is_docstring = (
        isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str)
    )
    return body[1:] if is_docstring else body


def _statement_suites(tree: ast.AST) -> Iterator[list[ast.stmt]]:
    """
    Yield every sequential statement list inside functions, try handlers, and match cases.
    """
    for node in ast.walk(tree):
        for attribute in SIMPLE_BODY_ATTRIBUTES:
            block = getattr(node, attribute, None)
            if isinstance(block, list) and len(block) >= 2 and all(isinstance(s, ast.stmt) for s in block):
                yield block
        if isinstance(node, ast.Try):
            for handler in node.handlers:
                if len(handler.body) >= 2:
                    yield handler.body
        if isinstance(node, ast.Match):
            for case in node.cases:
                if len(case.body) >= 2:
                    yield case.body


def _missing_blank_after_blocks(source: str) -> list[tuple[int, str]]:
    """
    Return ``(end_lineno, block_kind)`` where a compound block lacks a trailing blank line.
    """
    lines = source.splitlines()
    missing: list[tuple[int, str]] = []
    for suite in _statement_suites(ast.parse(source)):
        for prev, nxt in pairwise(suite):
            if not isinstance(prev, COMPOUND_BLOCKS):
                continue
            end_line = prev.end_lineno or prev.lineno
            decorators = getattr(nxt, "decorator_list", None) or []
            start_line = decorators[0].lineno if decorators else nxt.lineno
            has_blank = any(lines[idx - 1].strip() == "" for idx in range(end_line + 1, start_line))
            if not has_blank:
                missing.append((end_line, type(prev).__name__))
    return missing


def _is_private_helper(name: str) -> bool:
    """
    Return whether ``name`` is a non-dunder private helper name.
    """
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def _ordering_violations(source: str) -> list[tuple[int, str]]:
    """
    Return ``(lineno, detail)`` where public functions/methods appear after private helpers.
    """
    tree = ast.parse(source)
    violations: list[tuple[int, str]] = []
    seen_private: str | None = None
    for node in tree.body:
        if isinstance(node, FUNCTION_TYPES):
            if _is_private_helper(node.name):
                seen_private = seen_private or node.name
            elif seen_private is not None:
                violations.append((node.lineno, f"{node.name} after {seen_private}"))
        elif isinstance(node, ast.ClassDef):
            seen_priv_method: str | None = None
            for item in node.body:
                if isinstance(item, FUNCTION_TYPES):
                    if _is_private_helper(item.name):
                        seen_priv_method = seen_priv_method or item.name
                    elif seen_priv_method is not None:
                        violations.append((item.lineno, f"{node.name}.{item.name} after {seen_priv_method}"))
    return violations


def _late_constants(source: str) -> list[tuple[int, str]]:
    """
    Return ``(lineno, name)`` for module-level ``UPPER_CASE`` constants defined after functions.
    """
    tree = ast.parse(source)
    seen_function = False
    late: list[tuple[int, str]] = []
    for node in tree.body:
        if isinstance(node, FUNCTION_TYPES):
            seen_function = True
        elif seen_function and isinstance(node, ast.Assign):
            late.extend((node.lineno, t.id) for t in node.targets if isinstance(t, ast.Name) and t.id.isupper())
        elif (
            seen_function
            and isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id.isupper()
        ):
            late.append((node.lineno, node.target.id))
    return late


def _long_if_conditions(source: str) -> list[tuple[int, str]]:
    """
    Return ``(lineno, preview)`` for ``if``/``elif`` headers that are multiline, overlong, or multi-clause.
    """
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.If):
            continue
        segment = ast.get_source_segment(source, node.test) or ""
        bool_ops = sum(len(item.values) - 1 for item in ast.walk(node.test) if isinstance(item, ast.BoolOp))
        if "\n" in segment or len(segment) > MAX_IF_HEADER_LENGTH or bool_ops >= 2:
            preview = " ".join(segment.split())[:80]
            found.append((node.lineno, preview))
    return found
