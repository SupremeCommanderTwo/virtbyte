# Development guide

Conventions for Virtbyte contributors. Use Python 3.14 or newer and the repository
verification commands in this guide.

## Layout

A uv workspace with one distribution per component, each in the `src/` layout:

```
packages/
  contracts/src/virtbyte_contracts/   # wire models and errors shared by both sides
  agent/src/virtbyte_agent/           # host agent (FastAPI + libvirtpy), layered like the backend
  backend/src/virtbyte_backend/       # control plane (FastAPI)
  <package>/tests/unit/...            # mirrors the source tree
frontend/                             # React + TypeScript (Next.js)
tests/tools/                          # repository-wide checks (style, layers, mypy)
tools/                                # maintenance scripts, never imported by src
```

- **Imports point one way.** `contracts` imports neither `agent` nor `backend`;
  `agent` and `backend` never import each other. `tests/tools/test_layers.py`
  checks it.
- **The backend is layered** (the style of the `cloud_service` project): `routes/`,
  `schemas/`, `services/`, `repositories/`, `models/`, `domain/`, `workers/`,
  `integrations/`, `security/`, plus `main.py`, `lifespan.py`, `settings.py`, `db.py`,
  `dependencies/` and `errors/` packages.
  - Routes handle HTTP, dependency injection and response status.
  - Services coordinate use cases, authorization, transactions and durable task admission.
  - Repositories own SQL over the supplied `AsyncSession`. The SQL boundary is checked by
    `tests/tools/test_sql_boundary.py`.
  - Models define database mappings. Schemas define request and response contracts.
  - Domain modules contain business rules independent of HTTP, SQL and libvirt.
  - Workers deliver and settle durable tasks and collect observations.
  - Integrations implement external I/O. Security modules handle credentials and trust.
  - `main.py` assembles the application, `lifespan.py` owns shared runtime resources, and
    `server.py` starts the server.
- **Dependencies are explicit.** An endpoint asks for what it uses with
  `Annotated[ProjectService, Depends(get_project_service)]`; services get the request's
  `AsyncSession` from `get_db_session`, which commits when the endpoint returns.
  Shared runtime resources live on application state and have dedicated providers.
  Workers and long-lived WebSocket relays open short transactions for individual steps.
  Wake the task engine after the intent has committed.
- **Schemas cross the boundary, ORM rows do not.** A service takes the request model
  (`ProjectCreate`) and returns the response model (`ProjectView`), built with
  `model_validate` or a `View.of(...)` classmethod; the route returns it unchanged.
  Layers import downward only: routes -> services -> repositories, and schemas import
  none of them (`tests/tools/test_layer_direction.py`).
- **Tests mirror the source tree.** The tests of
  `packages/backend/src/virtbyte_backend/integrations/image_tool.py` live in
  `packages/backend/tests/unit/integrations/test_image_tool.py`. HTTP tests go under
  `routes/`, named after the router they call. A module with several test files gets a
  folder instead (`routes/compute/test_actions.py`). Shared fixtures live in the
  package's `conftest.py`, and tests that need qemu-img and bubblewrap set
  `pytestmark = needs_sandbox`, so moving a file never changes how it runs.
- Split a module when it passes about 400 lines or mixes unrelated concerns.

## Readability first

- Write for the next reader. Comments explain *why*; if a line needs a comment to
  say *what*, simplify the line.
- Small, single-purpose functions. Extract a well-named helper instead of nesting;
  aim for at most two levels of indentation.
- Aim for three or four explicit parameters, excluding `self` and `cls`.
  Prefer existing request models and cohesive typed values; count variadic parameters
  as explicit parameters. FastAPI endpoint and dependency signatures can reflect
  framework injection. A fixed external signature or cohesive constructor can use
  a preceding `# layout-parameters: reason` comment explaining the exception.
- Keep compound control-flow bodies within 15 executable source lines. Include
  multiline expressions and nested bodies in this count, excluding blank lines and
  comments. Use `# layout-block: reason` immediately before the first statement
  of a body when splitting a cohesive algorithm would make it less readable.
- Prefer bounded iteration, iterators and comprehensions. Every necessary `while`
  loop has a preceding `# layout-while: reason` comment describing its runtime
  termination condition. Keep resource lifetime, cancellation and retry behavior intact.
- `tests/tools/test_refactoring_limits.py` enforces these limits across authored
  production Python and tools. Document any necessary structural exception with a
  specific reason adjacent to the affected definition or block.
- Descriptive names. No abbreviations except well-known ones (`xml`, `uuid`, `mac`,
  `cpu`, `vm`). No single-letter names outside tiny comprehensions.
- **Blank lines between steps.** A run of more than five statements without a blank
  line must be split where the purpose changes (validate, compute, emit). A guard
  clause at the top and the final `return` are blocks of their own. One multi-line
  statement counts as one. In tests, separate arrange, act and assert.
  `tests/tools/test_code_layout.py` enforces this.
- **Public first, helpers last.** A module (or class) reads top-down: public API,
  then the private `_helpers` it calls. Exceptions: anything needed at import time
  (decorator arguments, constants, class bodies) is defined above its use, and the
  `if __name__ == "__main__":` guard is last. Closures stay where Python needs them.

## Control flow and errors

- Handle edge cases first, then return or raise; the main path stays unindented.
- No `else` after `return`, `raise` or `continue`. For three or more branches use a
  dispatch `dict`, `match` or polymorphism.
- Keep `try` blocks to the single call that can raise. Catch specific exceptions;
  never a bare `except:`; `except Exception` only to re-raise or at a top-level
  boundary. No long `try/except` ladders: split the work into functions.
- Errors callers should handle subclass `VirtbyteError` (`virtbyte_contracts.errors`)
  and are chained with `raise ... from error`. Each error module defines its HTTP
  mapping, and the shared handler translates service errors at the API boundary.

## Typing

- Every function has full annotations, including `-> None`. `mypy --strict` passes
  with no suppression that lacks an explanatory comment (it runs inside `pytest`, in
  `tests/tools/test_types.py`).
- Avoid `Any`; say why if unavoidable. Use `list[str]`, `X | None`, `type Alias = ...`
  and PEP 695 generics. No `Optional`, `List`, `Dict`, `TypeAlias` or `Generic`; no
  `from __future__ import annotations` (annotations are lazy in 3.14).
- Optional values are `X | None` with an explicit `= None`. Keyword-only (`*,`) for
  boolean flags and for anything beyond one or two obvious parameters.
- Give numeric and string defaults descriptive names and annotate immutable constants
  with `Final`. Narrow types using validation and guards instead of `typing.cast`.
- No mutable defaults, no global state, no import-time side effects, no `import *`.
- Every public module defines `__all__`. Each package ships `py.typed`.

## Documentation

- Every module, class, function and method has a docstring: a summary line, plus
  detail only when behaviour is not obvious. This includes private helpers and
  closures. Tests are exempt.
- The summary starts on the line after the opening quotes (ruff `D213`):

  ```python
  def get_node(self, node_id: UUID) -> NodeRecord:
      """
      Return one node.

      :param node_id: the node.
      :raises NodeNotFoundError: if it does not exist.
      """
  ```
- reStructuredText fields. **Every parameter has a `:param name:` line** saying what
  it means (unit, allowed values, edge cases), not its type. Add `:return:` unless
  the summary says it, and `:raises:` for each exception callers should expect.
  `tests/tools/test_docstrings.py` checks the parameters.
- Do not write docstrings that only repeat the signature.

## Tooling

- `ruff format` and `ruff check` (line length 120, rules `E F W I UP B SIM RET N A
  PLW2901 RUF PERF ARG PIE ASYNC S D213`), `mypy --strict --warn-unreachable`, `pytest`.
- Coverage must stay at 97% or more across production packages and tools (`pytest --cov`).
- A hook with a fixed signature gets a `noqa` that says why; an unused argument
  elsewhere is a smell.
- The frontend check runs ESLint, TypeScript (including unused locals and parameters),
  and Knip for unused files, exports and dependencies. Use `pnpm -C frontend check:unused`
  to run the dependency and export analysis alone. Keep internal declarations private and
  remove unused frontend wrappers and packages. `uv` is an external binary used by the API
  generator and is explicitly listed in `frontend/knip.json`.
- Gate before finishing a change:

```
uv run ruff format --check . && uv run ruff check . && uv run pytest --cov
pnpm -C frontend check && pnpm -C frontend build
```

## Testing

- Names state the behaviour (`test_a_client_without_a_certificate_is_rejected`); one
  behaviour per test; `parametrize` for variations; every bug fix has a test that
  fails without it.
- Use real objects. The infrastructure boundary is libvirtpy's in-memory
  `FakeLibvirt`/`AsyncFakeTransport`, real TLS sockets and a real Postgres, not mocks
  of our own code.
- Tests requiring real libvirt, QEMU or other host dependencies skip when those
  prerequisites are unavailable. See the [testing runbook](runbooks/testing.md).
- Never claim an infrastructure capability works without evidence; say what ran and
  what did not.

## Frontend

- The API client is generated from the backend OpenAPI schema (`pnpm gen:api`); never
  hand-write API types. TypeScript is strict. Same readability rules apply: small
  components, early returns, descriptive names, comments for *why*.
- **Layers**: `app/` contains Next.js entry points and global styles. The UI composes
  `components/`, `queries/`, `api/` and `lib/` below it. Keep imports directed
  toward lower layers. Generated API types may be imported where needed.
  `tests/tools/test_frontend_layers.py` checks the lower-layer boundaries.
  - Application and section components compose user workflows and delegate data access
    and mutations to queries.
  - `components/` render and hold UI state: forms, tables, badges. They may use query
    hooks. Group them in a folder by area (`project/`, `vm/`) once an area has several.
  - `queries/` are the only code that calls `api` (the generated client) or `fetch`:
    one module per resource with its query keys, `useXxx` hooks and mutations. A
    mutation invalidates what it changed, so callers need no refresh callbacks.
  - `api/` holds the client (CSRF), `unwrap`/`ensureOk` and the idempotency keys. `lib/`
    holds pure helpers and small hooks with no data fetching.
- **Errors**: wrap every call in `unwrap(result, fallback, overrides)` or `ensureOk`; the
  user sees the backend's `detail` unless a page needs its own text for a status.
- **A choice by kind is a table** (`Record<Kind, ...>`), not a ladder of ternaries or a
  `switch`: TypeScript then reports a kind that was added and not handled.
- **Frontend checks**: run `pnpm -C frontend check` for ESLint, TypeScript and Knip,
  followed by `pnpm -C frontend build`. Use the existing formatting conventions in
  edited files.
