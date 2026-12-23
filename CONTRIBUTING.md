# Contributing to Virtbyte

Read the [development guide](docs/development.md) before making changes. It defines
our Python, TypeScript, repository layout, and testing conventions.

## Submitting changes

Use [GitHub Issues](https://github.com/SupremeCommanderTwo/virtbyte/issues) to report bugs or discuss substantial changes. Fork the repository, create a focused branch, and open a pull request against `main`. Include reproduction steps for fixes and describe the relevant checks you ran. Follow the [code of conduct](CODE_OF_CONDUCT.md) and report security issues through [SECURITY.md](SECURITY.md).

Contributions to Virtbyte are submitted under the [MIT License](LICENSE). Preserve applicable third-party notices when including external code.

## Architecture

- The FastAPI backend is a modular monolith with API, workflows, scheduler, and durable tasks.
  It uses direct service calls without a message broker.
- The backend communicates with host agents using mandatory mutual TLS and pinned certificates.
  Host agents use libvirtpy's `AsyncLibvirtClient`. Console traffic and events use WebSocket relays.
- Shared Pydantic wire models live in `packages/contracts`. Contract changes are additive.
- Keep libvirt access in typed libvirtpy models. Avoid XML string construction and never turn user input into host commands.
- Keep domain decisions independent of HTTP, database access and libvirt.
- Infrastructure operations are durable, idempotent and retryable. A timeout does not establish that
  an operation stopped. Bound concurrency, retries and timeouts.
- Enforce authorization and tenant isolation, and protect secrets at every boundary.

## Development

Follow the [setup instructions](README.md#development). Use fully typed Python, clear
control flow, documented public interfaces, and the structural limits in the development guide.
Keep the frontend API types generated from the backend OpenAPI schema. When the contract changes,
regenerate them with `pnpm -C frontend gen:api`.

## Before submitting a change

```sh
uv run ruff format --check .
uv run ruff check .
uv run mypy packages
uv run pytest --cov
pnpm -C frontend check
pnpm -C frontend build
pnpm -C frontend test:e2e
```

Run relevant tests for each change and report which checks ran. Review the complete diff,
including generated files, and use test fixtures for infrastructure operations when possible.
For live environments, follow the applicable [runbooks](docs/runbooks/operations.md).

## Local development tools

Contributors are responsible for understanding and reviewing their changes. Keep changes small
and reviewable, run the checks yourself, and protect credentials, private infrastructure data
and proprietary material. Keep personal tool instructions, prompts, configuration and local state
outside version control. Shared project rules belong in this guide and the development guide.
