<p align="center">
  <img src="docs/assets/brand/virtbyte-logo.svg" alt="Virtbyte logo" width="144" height="144">
</p>

<h1 align="center">Virtbyte</h1>

<p align="center">
  <strong>Virtualization management for KVM and QEMU</strong>
</p>

<p align="center">
  <a href="#features">Features</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#installation">Installation</a> ·
  <a href="#documentation">Documentation</a> ·
  <a href="#development">Development</a>
</p>

<p align="center">
  <a href="https://github.com/SupremeCommanderTwo/virtbyte/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/SupremeCommanderTwo/virtbyte/actions/workflows/ci.yml/badge.svg"></a>
  <a href="https://github.com/SupremeCommanderTwo/virtbyte/releases"><img alt="GitHub release" src="https://img.shields.io/github/v/release/SupremeCommanderTwo/virtbyte"></a>
  <a href="LICENSE"><img alt="MIT license" src="https://img.shields.io/badge/license-MIT-006d75"></a>
  <img alt="Python 3.14 or newer" src="https://img.shields.io/badge/Python-3.14%2B-3776AB?logo=python&logoColor=white">
  <img alt="Linux" src="https://img.shields.io/badge/Linux-KVM-FCC624?logo=linux&logoColor=black">
  <img alt="PostgreSQL 17" src="https://img.shields.io/badge/PostgreSQL-17-4169E1?logo=postgresql&logoColor=white">
  <img alt="TypeScript" src="https://img.shields.io/badge/TypeScript-React-3178C6?logo=typescript&logoColor=white">
</p>

Virtbyte is a web-based control plane for managing virtual machines, hypervisor hosts,
storage and networking through libvirt. Manage a single Linux KVM host or an enrolled
fleet from one interface, with project-based access, durable infrastructure tasks and
browser consoles.

![Virtbyte workloads interface with demonstration virtual machines](docs/assets/workloads.png)

*The workloads interface with example data.*

## Features

| Area | Capabilities |
| --- | --- |
| **Virtual machines** | Discover and adopt existing guests, provision from a blank disk or image, configure hardware, start, stop, reboot, clone and resize. |
| **Console and installation** | Browser VNC and serial consoles, virtual keyboard, clipboard, ISO library and read-only browser ISO streaming. Select a local ISO while the VM is off and boot directly from it. |
| **Storage** | Manage libvirt storage pools and volumes, upload or pull disk images and ISOs, use templates and content libraries, import/export OVA and retain disks. |
| **Networking** | Virtual networks, distributed switches, VLANs, security groups, IP address management, floating IPs and host bonds. |
| **Data protection** | Snapshots, backup and restore, backup targets, scheduled backups and retention policies. |
| **Infrastructure** | Clusters, enrolled hosts, inventory, maintenance mode, placement, resource pools and host compliance. |
| **Monitoring and automation** | VM and host metrics, alarms, task history, audit events, scheduled tasks, REST API, API tokens and a Terraform provider. |
| **Access control** | Projects, quotas, resource ownership, custom roles, object permissions and OIDC authentication. |

The interface includes light and dark themes and supports English, Russian, German,
Spanish and Simplified Chinese.

Live migration, cluster HA/DRS and fault tolerance are available as advanced capabilities.
Their operation depends on the selected hypervisor, shared storage, network configuration
and host capabilities. See the [verification runbook](docs/runbooks/testing.md) for
tested environments and hardware-dependent features.

## Quick start

The local Docker stack is the simplest way to evaluate Virtbyte on a Linux KVM host.

### Requirements

- Linux with QEMU/KVM, running libvirt (`qemu:///system`) and access to `/dev/kvm`.
- Rootful Docker Engine with Docker Compose v2.
- `uv`, Python 3.14 or newer and OpenSSL for initialization.
- A user with access to the Docker daemon and host libvirt.

Clone the repository and run the following commands.

```bash
git clone https://github.com/SupremeCommanderTwo/virtbyte.git
cd virtbyte
tools/docker.sh init
tools/docker.sh up -d --build
```

Open **<http://localhost:8080>**.

The stack builds the web interface, starts PostgreSQL, applies database migrations and
runs the control plane. Local mode grants platform administrator access to loopback
connections. For access by other users, use a deployment configured with HTTPS and OIDC.

### Enroll the hypervisor

1. Open **Clusters → Add node**, select **This server**, and create an enrollment invitation.
2. Verify the displayed certificate fingerprint. Run the generated enrollment command
   using the Docker helper as described in the [local Docker guide](docs/runbooks/docker.md).
3. Start the enrolled agent with `tools/docker.sh up -d` and wait for the node to become online.

### Provision and boot a VM

Agents initially report inventory only. To enable the local VM and browser media workflows,
edit the following entries in `.local/docker/compose.env`:

```dotenv
VIRTBYTE_ALLOW_VM_ACTIONS=true
VIRTBYTE_ALLOW_PROVISIONING=true
VIRTBYTE_APPROVED_STORAGE_POOLS=<pool-uuid>
VIRTBYTE_APPROVED_NETWORKS=<network-uuid>
VIRTBYTE_ALLOW_CONSOLE=true
VIRTBYTE_ALLOW_ONLINE_OPS=true
VIRTBYTE_ALLOW_BROWSER_ISO=true
```

Replace the pool and network values with UUIDs of resources on the host. You can obtain
them with `virsh -c qemu:///system pool-uuid NAME` and
`virsh -c qemu:///system net-uuid NAME`. Use existing active storage and networking
resources.

```bash
tools/docker.sh up -d
```

Open **Workloads → New VM** and create a VM with a blank disk and the approved pool and
network. Open its console, select a local bootable ISO while the VM is stopped, then
press **Start**. Keep the browser open while the guest reads the ISO. After installation,
eject it and restart the guest.

See the [local Docker guide](docs/runbooks/docker.md) and
[browser ISO guide](docs/runbooks/browser-media.md) for configuration, connection
lifetime and service management.

## Installation

Choose the deployment that fits your infrastructure. Each method uses a PostgreSQL-backed
control plane and an enrolled agent on each hypervisor.

| Method | Intended deployment | Guide |
| --- | --- | --- |
| Local Docker | Evaluation and single-host development | [Local Docker](docs/runbooks/docker.md) |
| Docker / Podman Compose | Containerized control plane with native or containerized agents | [Container deployment](docs/runbooks/deploy-containers.md) |
| Native Linux (systemd) | Single-host appliance or separate control-plane and hypervisor servers | [Native installation](docs/runbooks/deploy-plain-os.md) |
| DEB / RPM | Native installation using release or locally built packages | [Package installation](docs/runbooks/deploy-plain-os.md#variant-1c-via-deb--rpm-nfpm) |
| Kubernetes | Helm-managed control plane with external agents or KVM worker nodes | [Kubernetes deployment](docs/runbooks/deploy-kubernetes.md) |

### Containerized deployment

On the control-plane server, prepare environment configuration and PKI from the checkout.

```bash
cp deploy/.env.example deploy/.env
uv run python tools/pki_bootstrap.py \
  --out deploy/pki \
  --enrollment-host virtbyte.example.com \
  --secrets-out deploy/.secrets.env
```

Use your actual enrollment hostname. Merge the generated secrets into `deploy/.env`
and configure PostgreSQL, the HTTPS public origin, OIDC provider and reverse proxy.
Keep the root CA private key offline after setup.

```bash
docker compose -f deploy/compose.yaml --env-file deploy/.env up -d --build
```

Follow the [container deployment guide](docs/runbooks/deploy-containers.md) to configure
TLS and enroll your hypervisor agents. For the initial administrator, follow the
[identity setup](docs/runbooks/identity.md#administration).

### Native installation

The repository includes a systemd installer for Linux hosts. Install the prerequisites
(`uv`, Python 3.14 and, when building the frontend, Node.js 22+ and pnpm 10) before running
the installer from the checkout.

```bash
sudo bash deploy/os/install.sh \
  --role all-in-one \
  --enrollment-host virtbyte.example.com \
  --with-nginx
```

For separate control-plane and hypervisor servers, use the `control-plane` and `agent`
roles. The installer prepares the runtime, service accounts, configuration and systemd
units. Complete PostgreSQL, OIDC and TLS configuration, apply migrations and enroll the
agent using the [native installation guide](docs/runbooks/deploy-plain-os.md).

### Installation packages and Helm

Download published DEB, RPM and Helm packages from [GitHub Releases](https://github.com/SupremeCommanderTwo/virtbyte/releases) when available.
To build DEB and RPM packages locally, use the repository's packaging script, `uv`, `pnpm` and `nfpm`.

```bash
bash tools/build_packages.sh
```

Packages are written to `dist/packages/`. The packaged control plane and agent can be installed independently. For Kubernetes,
the [Helm chart](deploy/helm/virtbyte/) is included in the repository. Follow the
[Kubernetes guide](docs/runbooks/deploy-kubernetes.md) to configure images, secrets, TLS,
persistent storage and the desired agent topology.

## Architecture

```text
                     Browser / REST API
                             |
                      HTTPS / WebSocket
                             |
                  +---------------------+
                  |  Virtbyte backend   |------ PostgreSQL
                  | API, tasks, policy  |
                  +---------------------+
                       |          |
                   pinned mTLS   pinned mTLS
                       |          |
                 +---------+  +---------+
                 | Agent A |  | Agent B |   one per hypervisor
                 +---------+  +---------+
                       |          |
                    libvirt    libvirt
                       |          |
                    KVM/QEMU   KVM/QEMU
```

- **Backend** (`packages/backend`) — FastAPI control plane, SQLAlchemy/PostgreSQL,
  scheduling, inventory, authorization and durable task execution.
- **Agent** (`packages/agent`) — FastAPI and libvirtpy, executing host operations and
  reporting observed state. Communication with the backend uses mutual TLS and pinned
  certificates.
- **Contracts** (`packages/contracts`) — shared typed request and response models.
- **Frontend** (`frontend`) — React, Next.js and TypeScript with a generated OpenAPI
  client and browser console interfaces.

Console and browser ISO traffic is relayed through the backend and enrolled agent.
Host agents execute infrastructure operations under explicit capability grants.

## Documentation

- [Usage guide](docs/usage.md) — deployment, day-to-day operations and troubleshooting.
- [Operations guide](docs/runbooks/operations.md) — configuration, upgrades, health,
  backup and recovery.
- [Host enrollment](docs/runbooks/enrollment.md) — adding and securing hypervisors.
- [VM provisioning](docs/runbooks/provisioning.md) and [lifecycle](docs/runbooks/lifecycle.md).
- [Storage and images](docs/runbooks/images.md), [console](docs/runbooks/console.md)
  and [browser ISO](docs/runbooks/browser-media.md).
- [Identity and roles](docs/runbooks/identity.md) and [monitoring](docs/runbooks/monitoring.md).
- [Generated API types](frontend/src/api/schema.d.ts) and [Terraform provider](tools/terraform-provider-virtbyte/README.md).
  Export the OpenAPI JSON using `pnpm -C frontend gen:api`.

## Development

Use Python 3.14+, `uv`, Node.js 22+ and pnpm 10. PostgreSQL test binaries, `libvirtd`, QEMU (including `qemu-system-x86_64`, `qemu-img` and `qemu-io`),
`bubblewrap` and `xorriso` are needed for the full backend and agent test suites.

```bash
uv sync --frozen
pnpm -C frontend install --frozen-lockfile
```

Run the Python checks and frontend build.

```bash
uv run ruff format --check .
uv run ruff check .
uv run pytest --cov
pnpm -C frontend check
pnpm -C frontend build
```

When changing the HTTP API, regenerate the frontend types with
`pnpm -C frontend gen:api`. See [development](docs/development.md) and
[testing](docs/runbooks/testing.md) for setup, structural checks, real-libvirt tests and
browser verification.

## Releases

A pushed version tag such as `v0.1.0` triggers the release builds in
[GitHub Actions](.github/workflows/ci.yml). Regular branch and pull request CI
checks source changes. The release workflow builds Linux amd64 DEB and RPM packages
for the control plane and agent, Python wheels and source distributions, the static
frontend, the Helm chart and the Terraform client entrypoint.

For a successful tag, GitHub Releases receives the files and `SHA256SUMS`. Four
container images (backend, frontend, agent and local runtime) are published to
GitHub Container Registry with the version tag. The chart points to those images
and `containers.txt` lists their names.

All CI checks, including the configured 97% coverage threshold, must pass before
publication. The native packages require the host's Python 3.14 interpreter.
See the [release procedure](docs/runbooks/releases.md) for details and the [changelog](CHANGELOG.md) for project changes.

## Contributing

Contributions are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) and the
[development guide](docs/development.md) for project conventions and verification
requirements.

Report bugs and feature requests in [GitHub Issues](https://github.com/SupremeCommanderTwo/virtbyte/issues/new/choose).
For security vulnerabilities, follow the [security policy](SECURITY.md).

## License

Virtbyte is distributed under the [MIT License](LICENSE). Third-party dependencies
retain their respective licenses.
