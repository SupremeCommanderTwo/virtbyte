# Plain OS Deployment (`systemd`)

Virtbyte runs natively on Linux with `systemd` across three Plain OS variants:

| Variant | Layout | Best For |
| --- | --- | --- |
| **1A. Single-Host Appliance** | Control plane + PostgreSQL + Nginx TLS + `virtbyte-agent` on one KVM host | Homelabs, single-node appliances, local evaluation with native `bwrap` image uploads |
| **1B. Split Control Plane + Hypervisor Fleet** | 1–2 control-plane VMs/servers (Nginx TLS + `virtbyte-backend` + PostgreSQL) managing `N` KVM hosts running `virtbyte-agent` | Production clusters, HA control plane via `ClusterHaService` |
| **1C. Packaged Install (`.deb` / `.rpm`)** | `nfpm`-built packages (`virtbyte-control-plane`, `virtbyte-agent`) | Fleet automation and hosts without build tools |

## Prerequisites

- Linux x86_64/aarch64 with Python 3.14 runtime libraries, `util-linux` (`prlimit`), `xorriso`
- Control plane: PostgreSQL 17+, `qemu-utils` (`qemu-img`), `bubblewrap` (`bwrap`), Nginx (or another TLS reverse proxy)
- Hypervisor nodes: `libvirtd` / modular libvirt (`qemu:///system`), QEMU/KVM (`/dev/kvm`)

## Variant 1A / 1B via Shell Installer

From a checkout (with `uv` and `pnpm`, or pre-built `frontend/out`):

### Single-host appliance (1A)

```bash
sudo bash deploy/os/install.sh \
  --role all-in-one \
  --enrollment-host kvm01.example.com \
  --with-nginx
```

### Split control plane + hypervisor fleet (1B)

On each control-plane server:

```bash
sudo bash deploy/os/install.sh \
  --role control-plane \
  --enrollment-host ctrl.example.com \
  --with-nginx
```

On each KVM hypervisor host:

```bash
sudo bash deploy/os/install.sh --role agent
```

## Variant 1C via `.deb` / `.rpm` (`nfpm`)

Build packages on a build host with `uv`, `pnpm`, and `nfpm` (control plane `backend + frontend` and hypervisor `agent` build separately):

```bash
# Build control plane (backend + frontend) packages only
VIRTBYTE_VERSION=0.1.0 bash tools/build_control_plane_packages.sh

# Build hypervisor agent packages only
VIRTBYTE_VERSION=0.1.0 bash tools/build_agent_packages.sh

# Or build both separately in one pass (also supports --target control-plane|agent --packager deb|rpm)
VIRTBYTE_VERSION=0.1.0 bash tools/build_packages.sh
# Outputs dist/packages/virtbyte-control-plane_*.{deb,rpm} and virtbyte-agent_*.{deb,rpm}
```

Install `virtbyte-control-plane` on control-plane servers and `virtbyte-agent` on hypervisors, then run `tools/pki_bootstrap.py` on the control plane:

```bash
sudo /opt/virtbyte/venv/bin/python tools/pki_bootstrap.py \
  --out /etc/virtbyte/pki \
  --enrollment-host virtbyte.example.com
```

Move `/etc/virtbyte/pki/node-ca.key` offline after PKI setup.

## Configure, Migrate, and Start

1. **PostgreSQL** — Create role and database `virtbyte` and set `VIRTBYTE_DATABASE_URL` in `/etc/virtbyte/backend.env`.
2. **Backend config** — Edit `/etc/virtbyte/backend.env` (`VIRTBYTE_PUBLIC_ORIGIN`, `VIRTBYTE_OIDC_*`, `VIRTBYTE_CSRF_SECRET`, and for HA pairs shared `VIRTBYTE_CONSOLE_SECRET`, `VIRTBYTE_BACKUP_ENCRYPTION_KEY`, plus NFS/CephFS-backed `VIRTBYTE_IMAGE_DIR` if images are enabled).
3. **Migrate & start backend**:

   ```bash
   sudo systemctl start virtbyte-migrate
   sudo systemctl enable --now virtbyte-backend
   ```

4. **TLS Nginx proxy** — Edit `server_name` and certificate paths in `/etc/nginx/conf.d/virtbyte.conf` (copied from [plain-os.conf](../../deploy/nginx/plain-os.conf)), then:

   ```bash
   sudo nginx -t && sudo systemctl enable --now nginx
   ```

   If Nginx serves `/opt/virtbyte/frontend` directly, you may leave `VIRTBYTE_FRONTEND_DIR` unset in `backend.env`; otherwise leave it set when the backend serves static assets directly.

5. **Enroll hypervisor agents** — Create a host invitation in **Clusters -> Add node**, then on the hypervisor host:

   ```bash
   sudo -u virtbyte-agent /opt/virtbyte/agent-venv/bin/virtbyte-agent enroll \
     --endpoint https://ctrl.example.com:8444 \
     --server-pin "$(cat /etc/virtbyte/pki/enrollment.pin)" \
     --state-dir /var/lib/virtbyte-agent
   ```

   Enable desired capabilities in `/etc/virtbyte/agent.env`, then run:

   ```bash
   sudo systemctl enable --now virtbyte-agent
   ```

## Control-Plane HA (Two+ Plain OS Backend Hosts)

When running 2+ `virtbyte-backend` servers against one PostgreSQL cluster behind HAProxy/keepalived/Nginx:
- Set identical `VIRTBYTE_CSRF_SECRET`, `VIRTBYTE_CONSOLE_SECRET`, and `VIRTBYTE_BACKUP_ENCRYPTION_KEY` on every replica.
- Copy the same `backend.{crt,key}`, `issuer.{crt,key}`, `enrollment.{crt,key}`, `node-ca.crt`, and `agent-client-ca.crt` to all replicas.
- `ClusterHaService` automatically coordinates `collector` and `task_engine` leader leases in PostgreSQL.
- If `VIRTBYTE_IMAGE_DIR` is enabled, back it with shared `RWX` storage (e.g. NFSv4/CephFS) mounted at the same path with `0700` `virtbyte:virtbyte` ownership.
