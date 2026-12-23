# The whole stack in Docker on one libvirt host

`deploy/compose.local.yaml` runs PostgreSQL, the migration, the backend (which serves the
built frontend) and an agent for the host it runs on. It is for development and evaluation
on a **rootful Linux Docker Engine** on the libvirt host itself. Docker Desktop or a remote
Docker context cannot see this host's libvirt. For a deployment others reach, use
`deploy/compose.yaml` with OIDC behind a TLS proxy ([operations](operations.md)).

Containers use the host's libvirt (`qemu:///system`): they start no second libvirt or QEMU.

## Start

From the repository root:

```bash
tools/docker.sh init            # once: .local/docker with secrets, a development PKI, agent state
tools/docker.sh up -d --build   # build the image, migrate, start
```

Open <http://localhost:8080>. The backend runs in **local mode**: no login, platform
authority for whoever reaches it. It allows this only on loopback, so every service uses
the host network and listens on 127.0.0.1 only. Use an SSH tunnel to reach it from another
machine.

`init` refuses to run twice, because `.local/docker` holds the database password and the
agent's identity. `tools/docker.sh` passes every other argument to `docker compose` with
the right files, for example `tools/docker.sh ps`, `logs -f backend` or `stop`. The IDE has
the same commands as *Docker: start / stop / logs (local stack)*.

| Port (127.0.0.1) | Service | Setting in `.local/docker/compose.env` |
| --- | --- | --- |
| 8080 | browser and API | `HTTP_PORT` |
| 8444 | enrollment listener (TLS) | `ENROLLMENT_PORT` |
| 8443 | agent (mutual TLS) | `AGENT_PORT` |
| 55433 | PostgreSQL | `POSTGRES_PORT` |

## Enroll this host

1. In the UI, open **Clusters → Add node**, choose *This server* and create the invitation.
2. Compare the fingerprint, then run the printed command through the helper and paste the
   token at the prompt:

   ```bash
   tools/docker.sh run --rm --no-deps agent \
     virtbyte-agent enroll --endpoint https://127.0.0.1:8444 \
     --server-pin sha256:FINGERPRINT --state-dir /var/lib/virtbyte-agent
   ```

3. `tools/docker.sh up -d`. Once `.local/docker/agent/enrollment.json` exists, the helper
   enables the agent's `node` profile, so the agent starts with the rest from then on. The
   node shows *Awaiting first report*, then *Online* within one poll.

Tested on Fedora 43 (SELinux enforcing, modular libvirt). The node came online with its
host, KVM, three existing VMs and four storage pools. Its network list stayed empty, and
the audit log filled with denials; the SELinux module under *Limits* is for exactly this.

## What the agent gets from the host

| Host resource | How | Why |
| --- | --- | --- |
| `/run/libvirt` | read-only directory bind, never relabeled | libvirt's socket; a directory survives a libvirt restart |
| network, PID and UTS namespaces | `network_mode`, `pid`, `uts: host` | loopback to the backend, this host's processes and host name |
| `/etc/os-release` | read-only bind | reports the host's OS, not the image's |
| `/dev/kvm` | device, only if it existed at `init` (`KVM_GID`) | the KVM accessibility in the host report |
| `.local/docker/agent` | private writable bind | identity, command journal, image cache |

The agent runs as your UID with the `libvirt` group. libvirt's polkit rule admits members of
that group, so your account must be in it (`getent group libvirt`). All capabilities are
dropped, the root filesystem is read-only, and no-new-privileges is set. The backend gets
only the public certificates and its own keys; the CA key stays in `.local/docker/pki`.

## Agent permissions

The agent is **observe-only** by default. Each change is a separate opt-in. Uncomment it in
`.local/docker/compose.env`, then run `tools/docker.sh up -d` again:

```dotenv
VIRTBYTE_ALLOW_VM_ACTIONS=true
VIRTBYTE_ALLOW_PROVISIONING=true
VIRTBYTE_APPROVED_STORAGE_POOLS=<libvirt pool uuid>     # virsh pool-uuid NAME
VIRTBYTE_APPROVED_NETWORKS=<libvirt network uuid>       # virsh net-uuid NAME
VIRTBYTE_ALLOW_CONSOLE=true
```

Read [lifecycle](lifecycle.md), [provisioning](provisioning.md) and
[management](management.md) first. With these switches the agent acts on the VMs that
libvirt already runs on this host.

## Limits

- **No image uploads.** Validation runs qemu-img inside bubblewrap, which a container cannot
  start, so `VIRTBYTE_IMAGE_DIR` stays unset and uploads answer *Image storage is not
  configured*. VMs can still be created from blank disks. Run the backend natively for
  images.
- **SELinux (Fedora, modular libvirt).** With `pid: host`, Docker does not label the
  agent's process, which runs as `spc_t`. Each libvirt daemon identifies its caller by
  reading `/proc/<pid>/stat`, and the policy denies that for `spc_t`. The audit log then
  fills with `virtnetworkd_t` / `virtstoraged_t` / `virtqemud_t` → `spc_t` denials on
  every poll. Worse, an enforcing `virtnetworkd_t` makes the network list come back
  **empty**. Review `deploy/selinux/virtbyte-libvirt-peer.cil` (directory search and file
  read only, nothing else) and load it once:
  `sudo semodule -i deploy/selinux/virtbyte-libvirt-peer.cil`. Remove it with
  `sudo semodule -r virtbyte-libvirt-peer`. `sudo semanage permissive -l` shows which
  daemons only log instead of denying.
- **Development PKI.** Certificates last 30 days. When they expire, stop the stack, remove
  `.local/docker` (this also drops the agent identity, but not the database volume) and
  start again from `init`.

## Stop and reset

```bash
tools/docker.sh stop           # keep everything
tools/docker.sh down           # remove the containers; the database volume stays
tools/docker.sh down -v        # also delete the database: every project, task and node
```

Removing containers never stops a VM.

## Development overlays (OIDC and Ceph)

- **Keycloak OIDC (`deploy/compose.local.oidc.yaml`):** run `uv run python tools/keycloak_dev.py`
  once after `tools/docker.sh init` to create `.local/docker/keycloak/virtbyte-realm.json` and
  `.local/docker/keycloak-credentials.json`. Subsequent `tools/docker.sh` calls include the
  Keycloak container and switch the backend to OIDC mode automatically.
- **Ceph config (`deploy/compose.local.ceph.yaml`):** place `ceph.conf` and a read-only
  keyring under `.local/docker/ceph/`; `tools/docker.sh` mounts it read-only into `agent` at
  `/etc/ceph`.

See [testing](testing.md) for the Playwright browser suite, real-libvirt E2E tests, and local labs.
