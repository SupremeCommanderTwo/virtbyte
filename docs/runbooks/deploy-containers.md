# Containerized Production Deployment (Docker / Podman Compose)

Virtbyte supports two production container topologies using the OCI targets in
[Dockerfile](../../deploy/Dockerfile) (`runtime` and `frontend-prod`):

| Variant | Control Plane | Hypervisor Agent | Best For |
| --- | --- | --- | --- |
| **2A. Hybrid Compose** *(Recommended)* | Docker Compose (`postgres`, `migrate`, `backend`, `frontend`, optional `caddy`) | Native `systemd` (`virtbyte-agent`) on KVM hosts | Standard Linux hypervisors (RHEL/Fedora/Debian/Ubuntu) |
| **2B. All-in-Compose** | Docker Compose | Containerized agent ([compose.agent.yaml](../../deploy/compose.agent.yaml)) | Immutable container OS hosts (Fedora CoreOS, Flatcar) |

Image validation runs in `container` sandbox mode (`VIRTBYTE_IMAGE_SANDBOX_MODE=container`, enabled
by default in [compose.yaml](../../deploy/compose.yaml)), applying `prlimit`,
Linux Landlock, seccomp-bpf, and a cleaned environment without needing container user namespaces.

## 1. Prepare Configuration and PKI

```bash
cp deploy/.env.example deploy/.env
uv run python tools/pki_bootstrap.py \
  --out deploy/pki \
  --enrollment-host virtbyte.example.com \
  --secrets-out deploy/.secrets.env
```

Merge the generated values from `deploy/.secrets.env` into `deploy/.env`, fill in
`VIRTBYTE_PUBLIC_ORIGIN` and `VIRTBYTE_OIDC_*`, and move `deploy/pki/node-ca.key` offline.

## 2. Build or Pull Images

```bash
docker build --network host -f deploy/Dockerfile --target runtime -t virtbyte:local .
docker build --network host -f deploy/Dockerfile --target frontend-prod -t virtbyte-frontend:prod .
```

## 3. Launch Control Plane (Variant 2A)

### Option A: With built-in PostgreSQL + Caddy Auto-TLS

```bash
docker compose -f deploy/compose.yaml -f deploy/compose.tls.yaml --env-file deploy/.env up -d
```

### Option B: Behind your own reverse proxy (Nginx / HAProxy / Traefik)

```bash
docker compose -f deploy/compose.yaml --env-file deploy/.env up -d
```

Point your TLS reverse proxy at `127.0.0.1:${VIRTBYTE_FRONTEND_PORT:-8080}` (upgrade WebSockets
on `/api/v1/`, set `client_max_body_size 1100m`, and forward `X-Forwarded-*`). Enrollment
listens directly over TLS on `${VIRTBYTE_ENROLLMENT_PORT:-8444}`.

### Option C: With external PostgreSQL

Set `VIRTBYTE_DATABASE_URL` in `deploy/.env` and include [compose.external-db.yaml](../../deploy/compose.external-db.yaml):

```bash
docker compose -f deploy/compose.yaml -f deploy/compose.external-db.yaml --env-file deploy/.env up -d
```

Add Prometheus + Grafana monitoring at any time with `-f deploy/compose.monitoring.yaml`.

## 4. Deploy Hypervisor Agents

- **Native `systemd` (Variant 2A):** Follow [deploy-plain-os.md](deploy-plain-os.md) with `--role agent`.
- **Containerized (Variant 2B):** On each KVM host with rootful Docker/Podman:

  1. On enforcing Fedora/RHEL SELinux hosts, load the peer policy once:

     ```bash
     sudo semodule -i deploy/selinux/virtbyte-libvirt-peer.cil
     ```

  2. Create a host invitation in **Clusters -> Add node**, then enroll and start:

     ```bash
     export LIBVIRT_GID=$(getent group libvirt | cut -d: -f3)
     docker compose -f deploy/compose.agent.yaml run --rm agent \
       virtbyte-agent enroll --endpoint https://virtbyte.example.com:8444 \
       --server-pin "$(cat deploy/pki/enrollment.pin)" --state-dir /var/lib/virtbyte-agent
     docker compose -f deploy/compose.agent.yaml up -d
     ```
