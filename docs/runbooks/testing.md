# Verification, real-libvirt E2E, and browser testing

## Automated test gates

Run the full backend and frontend verification gates from the repository root:

```bash
uv run ruff format --check .
uv run ruff check .
uv run pytest --cov
pnpm -C frontend check
pnpm -C frontend build
pnpm -C frontend test:e2e
```

## Real `libvirtd` and QEMU/KVM E2E

`packages/backend/tests/e2e/test_real_libvirt.py` starts an isolated unprivileged `libvirtd`
(`qemu:///session`), enrolls a real `virtbyte-agent` over mTLS, and runs:

- Host, pool, and network discovery through `Collector`.
- VM provisioning (`qcow2` root + data disk), offline reconfiguration, offline snapshots
  (create/revert/delete), checksummed backup export/restore/delete, and VM deletion with
  retained disk cleanup.
- Live QEMU/KVM domain adoption, live QEMU VNC `RFB` handshake through the backend-to-agent
  mTLS console WebSocket relay, and `start` lifecycle transition.

The suite skips automatically if `libvirtd` or `qemu-system-x86_64` is absent. The full
97% coverage gate includes these integration tests. Install libvirt, QEMU and `qemu-io`
before running the gate. GitHub Actions installs these tools and the tests use software
emulation when KVM is unavailable.

## Playwright browser E2E

- **Intercepted UI suite (`pnpm -C frontend test:e2e`):** serves the built `frontend/out/`
  static export and exercises sign-in, all 16 workspace/platform navigation sections, the
  4-step provisioning wizard (image, data disk, retained disk, cloud-init, auto-placement),
  stopped-VM management (snapshots, backups, idempotent retry on transient 503, force-stop,
  delete confirmation), WebSocket serial console, and held-task operator recovery.
- **Full live-stack Chromium E2E (`uv run python tools/live_browser_e2e.py`):** boots a
  temporary PostgreSQL instance, real `libvirtd` (`qemu:///session`), real enrolled mTLS
  `virtbyte-agent`, and `virtbyte-backend` serving `frontend/out/`, then runs
  `frontend/e2e/live-stack.spec.ts` in Chromium to discover the live node, provision a VM via
  the UI onto `libvirtd`, and delete it.

## Developer lab & check scripts

- `uv run python tools/cloud_init_lab.py` — exercises `build_seed` (`xorriso`), Netplan v2
  networking, deterministic ISO bytes, and `Provisioner` replay against real `libvirtd`.
- `uv run python tools/ceph_lab.py` — probes local `ceph` / `rbd` / `rados` availability.
- `uv run python tools/db_check.py` — runs backend E2E and route suites against PostgreSQL.
- `uv run python tools/keycloak_dev.py` — generates a private local Keycloak realm under
  `.local/docker/keycloak/` for `deploy/compose.local.oidc.yaml`.

## What was and was not verified

- **Verified:** unit/tool/integration tests (`uv run pytest --cov`), `packages/backend/tests/e2e/test_real_libvirt.py`,
  `tools/cloud_init_lab.py`, `pnpm -C frontend test:e2e`, and `uv run python tools/live_browser_e2e.py`
  on Fedora 43 with `/dev/kvm`, `libvirtd` 11.6, QEMU 10.1, PostgreSQL, and Chromium.
- **Not verified here:** live Keycloak container OIDC login (`compose.local.oidc.yaml`),
  multi-host live migration/HA/COLO, and Ceph/RBD (`librados` / Ceph cluster absent).
