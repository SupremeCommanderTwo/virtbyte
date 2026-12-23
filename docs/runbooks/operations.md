# Operating Virtbyte

Virtbyte is a backend (API, task engine, collector, static frontend) with PostgreSQL, and
one **agent** per hypervisor host. Agents are called by the backend over mutual TLS with
pinned certificates; no broker sits between them.

## Choose a deployment

| Part | Recommended | Why |
| --- | --- | --- |
| Everything on one libvirt host, for development or evaluation | `deploy/compose.local.yaml` through `tools/docker.sh` ([docker](docker.md)) | Loopback only, local mode, agent on the host's libvirt; no image uploads |
| Backend + PostgreSQL | `deploy/compose.yaml` (or systemd + your PostgreSQL) | Stateless container, schema in PostgreSQL |
| Backend with image uploads | **Native** (systemd) | Image validation uses bubblewrap, which needs user namespaces; a default container cannot create them (it fails closed). Verified: `bwrap` is refused in the Docker used for testing, even with seccomp relaxed. |
| Agent | **Native** (systemd) | Needs libvirt's socket, `/dev/kvm` visibility and a durable state directory |

A reachable backend needs OIDC and an `https` public origin. Terminate TLS in a reverse
proxy (nginx, Caddy, HAProxy) that forwards `X-Forwarded-*`, upgrades WebSockets on
`/api/`, and is listed in `VIRTBYTE_TRUSTED_PROXIES`. Without OIDC the backend refuses
anything but loopback (local operator mode has platform authority with no login).

## Backend with Docker Compose

```bash
docker build --network host -f deploy/Dockerfile -t virtbyte:local .   # repo root
cp deploy/.env.example deploy/.env                  # fill it in; it is git-ignored
docker compose -f deploy/compose.yaml --env-file deploy/.env up -d
```

Compose refuses to start without the database password, the public origin, the OIDC
settings and a CSRF secret. A one-shot `migrate` service runs before the backend; the
backend healthcheck is `/readyz`. The backend listens on `127.0.0.1:${VIRTBYTE_PORT}`
only: put your proxy in front. Logs are JSON on standard error.

Add monitoring with `-f deploy/compose.monitoring.yaml` (see
[monitoring](monitoring.md)). Bind mounts carry `:z` so SELinux hosts relabel them.

## Native install (systemd)

1. Create accounts: `useradd -r virtbyte`, `useradd -r virtbyte-agent` (the agent also joins
   the host's libvirt group, see the unit).
2. Install into a venv: `uv sync --frozen --no-dev --all-packages` from a checkout and copy
   the venv to `/opt/virtbyte/venv`, and `pnpm -C frontend build` into
   `/opt/virtbyte/frontend`. Install `qemu-img` and `bubblewrap` (backend, for images) and
   `xorriso` (agent, for cloud-init).
3. Copy `deploy/examples/{backend,agent}.env` to `/etc/virtbyte/` (root:service-group,
   mode 0640) and `deploy/systemd/*.service` to `/etc/systemd/system/`.
4. Create the database and role, then migrate **before every start of a new version**:
   `systemctl start virtbyte-migrate`. Normal startup never changes the schema, and
   `/readyz` stays 503 until the schema is at the revision the code needs.
5. `systemctl enable --now virtbyte-backend` and, on each hypervisor host,
   `systemctl enable --now virtbyte-agent`.

The units drop all capabilities, make the system read-only except their state directory,
and bound memory and tasks. They do **not** restrict namespaces on the backend (bubblewrap
needs them) or hide `/dev` from the agent (it reports `/dev/kvm`). `systemd-analyze verify`
accepts them (only the not-yet-installed binaries are reported).

## Adding a host

Create an invitation in the UI (Clusters → Add node), then on the host run
`virtbyte-agent enroll` and start the service: see [enrollment](enrollment.md). Guest
changes, provisioning, force-stop, deletion and consoles are separate opt-ins in
`agent.env` ([lifecycle](lifecycle.md), [provisioning](provisioning.md),
[management](management.md), [console](console.md)); the default is observe-only.

## Configuration reference

Backend (`VIRTBYTE_*`): `DATABASE_URL`, `AUTH_MODE`, `PUBLIC_ORIGIN`, `OIDC_ISSUER`,
`OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`, `CSRF_SECRET`, `HTTP_HOST`, `HTTP_PORT`,
`TRUSTED_PROXIES`, `FRONTEND_DIR`, `LOG_LEVEL`, `LOG_FORMAT`, `NODE_SUSPECT_SECONDS`,
`NODE_OFFLINE_SECONDS`, `EVENT_RETENTION_DAYS`, `COLLECTOR_*`, `TASK_INTERVAL_SECONDS`,
`NODE_CA`, `AGENT_CLIENT_CERT`, `AGENT_CLIENT_KEY`, the enrollment group (`NODE_ISSUER_*`,
`AGENT_CLIENT_CA`, `ENROLLMENT_*`), `IMAGE_DIR`, `QEMU_IMG_PATH`, `BUBBLEWRAP_PATH`,
`PROVISION_REQUIRES_KVM`, `METRICS_TOKEN_FILE`, `METRICS_ALLOWED_HOSTS`,
`METRICS_TOKEN_MOUNTED`. Agent (`VIRTBYTE_AGENT_*`): see `deploy/examples/agent.env`.
Both example files are loaded by the test suite, so a misspelled or removed setting fails
CI. Settings are read once at startup; restart to change them.

## Health

- `GET /healthz`: the process is serving; never touches the database.
- `GET /readyz`: PostgreSQL answers and the schema is at the code's head revision.
  Use it for load balancers and orchestrators; use `/healthz` for restart decisions.
- A node's own health is its state in the UI (joining, online, degraded, suspect,
  offline, revoked), judged by backend receipt time.

## Upgrade

1. Back up (below). 2. Deploy the new code. 3. Run the migration (`virtbyte-migrate` or the
compose `migrate` service). 4. Restart the backend, then the agents. Upgrade the backend
first: agents advertise capabilities and the backend ignores what it does not know.
Migrations are forward-only; to go back, restore the backup taken in step 1.

## Backup and restore

Back up together, because they describe one state:

- **PostgreSQL**: `pg_dump --format=custom virtbyte > virtbyte.dump`. It holds desired
  state, reservations, tasks, sessions and the audit trail.
- **Image directory** (`VIRTBYTE_IMAGE_DIR`): READY images exist only there; the database
  holds their checksums, not their bytes.
- **Each agent's state directory** (`/var/lib/virtbyte-agent`): the enrolled identity, the
  command journal (the record that makes retries safe and fences stale commands) and the
  image cache. Never delete or share a journal to get past an ownership error.
- **Certificates and keys** in `/etc/virtbyte` (the node CA, the enrollment issuer; keep
  the root CA key offline).

Restore PostgreSQL with `pg_restore --clean --if-exists -d virtbyte virtbyte.dump`, restore
the files, run the migration, then start the backend. The backend does not trust observed
state it restored: nodes show stale until agents report again. These commands were not
rehearsed in this phase.

Retained disks, tombstoned VMs and held tasks are evidence. Do not edit the database to
free quota or capacity; use the documented commands.

## Troubleshooting

| Symptom | Look at |
| --- | --- |
| Backend exits at start | The first line of its log is a `ConfigurationError` or validation error naming the setting. |
| `/readyz` is 503 | `database unavailable`, or run the migration. |
| Node stuck "joining" | The backend cannot reach `endpoint`, or the pin changed (the node's `connection_error`). |
| Tasks stay WAITING | The node is stale, in maintenance (starts and provisioning only), or the task is held for an operator. |
| Images stay PENDING / FAILED `tool_failed` | bubblewrap cannot create a namespace (containers), or `qemu-img` is missing. |
| No console | The guest must be running, the agent needs `ALLOW_CONSOLE`, and the VM generation must not change while open. |
| UEFI guest will not define | Needs ACPI; every definition carries it since Phase 7. |

## Not covered

High availability, multiple backend replicas (the collector, task engine and console
relays are per process and not leader-elected), automatic agent certificate renewal,
snapshots, migration and independent backup tooling. SELinux: the agent runs as an
unconfined service on a stock Fedora host in the tests. The policy module in
`deploy/selinux` applies only to a **containerized** agent, whose libvirt peer is `spc_t`
([docker](docker.md)). It covers virtqemud, virtnetworkd and virtstoraged.
