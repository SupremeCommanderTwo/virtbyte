# Provisioning stopped VMs

Phase 6 creates a **stopped** x86_64 VM with one new qcow2 root disk (blank, or filled
from a READY [image](images.md)) and one virtio NIC on an existing libvirt network. It
uses libvirt volume creation and domain definition built from typed libvirtpy models;
no XML is concatenated and no request field is a path, bridge name or command. The VM
is never started by provisioning. Not in this phase: cloud-init, retained and data
disks, Ceph RBD and shared-storage identity.

## Approve an agent deliberately

Provisioning is a second opt-in on top of [guest actions](lifecycle.md):

```text
VIRTBYTE_AGENT_ALLOW_VM_ACTIONS=true
VIRTBYTE_AGENT_ALLOW_PROVISIONING=true
VIRTBYTE_AGENT_APPROVED_STORAGE_POOLS=POOL_UUID,POOL_UUID   # libvirt pool UUIDs
VIRTBYTE_AGENT_APPROVED_NETWORKS=NETWORK_UUID               # libvirt network UUIDs
VIRTBYTE_AGENT_REQUIRE_KVM=true                             # false only for development
```

Approval comes from the host's configuration, never from the API. The agent refuses to
start with provisioning enabled and nothing approved. Only active **directory** pools
and active networks are used; discovery stays read-only and creates no pools, bridges or
networks. The agent then advertises `vm-provision-v1` and `vm-image-v1`, keeps a
verified image cache in `<operations>/images` and the journal of every command.

## API (platform admins; `Idempotency-Key` and CSRF required)

- `GET /api/v1/networks`, `GET /api/v1/storage/pools`: opaque ids to choose from.
- `POST /api/v1/projects/{p}/provision` pins `storage_pool_id` and `network_id` (same
  node). `POST .../schedule` takes 1 to 16 `candidates` of such pairs and picks one.
  Both take `name` (1-64 letters, digits, `.` `_` `-`), `vcpus` 1-256, `memory_mib`
  64-1048576, `disk_gib` 1-1024 and optionally `image_version_id` or `template_id`
  (not both). A template supplies the image and the sizes unless
  `override_template_sizes` is set.
- `GET .../disks`: the project's disks (`RESERVED`, `READY`, `RECOVERY_REQUIRED`).

Both answer `202` with the task; acceptance does not mean a disk or guest exists.

## What placement checks

Inside one transaction that locks the project, then the candidate nodes in id order:
project quota; the image is READY in the project and its virtual size fits the disk; then
per candidate, a node that is online with fresh data, not revoked or in maintenance, with
the provisioning (and, for images, image) capability, KVM reported by libvirt (waive with
`VIRTBYTE_PROVISION_REQUIRES_KVM=false` only together with the agent's
`REQUIRE_KVM=false`), x86_64, a running directory pool, an active network, an unused VM
name on that node, enough memory (1 GiB stays for the host), no CPU overcommit, and free
space in the pool after every reserved disk. Managed VMs count at the larger of their
recorded and observed size, stopped and failed ones included; unmanaged observed guests
count too. Scheduling maximizes the memory left, then ascending node, pool and network
ids. The choice is committed with the reservation, so a retry never moves the VM. Pair
order and duplicates do not matter; pinned and scheduled requests have separate
idempotency scopes. A refusal commits nothing and names the reason per node.

## Delivery and recovery

A `provision` task is delivered like any other (see lifecycle): for an image, the backend
first makes sure the agent caches it (`HEAD`, then `PUT /v1/images/{sha256}` over the
pinned mTLS connection; the agent checks length and SHA-256 and re-hashes on every use).
The agent journals the command, then looks before it acts: a domain already defined under
the VM's UUID is accepted only if name, vCPUs, memory and MAC match (otherwise
`mismatch`, never touched); a leftover volume from an interrupted image copy is replaced
while no domain exists; the domain is defined last. A repeated command answers from the
journal. Success needs the stopped state; the disk then becomes `READY`. A refusal marks
the disk `RECOVERY_REQUIRED` and keeps every reservation, since the volume or domain may
exist. Maintenance holds a queued provision. A pool or network that disappears from a
host while a disk or port uses it stays in the inventory as inactive.

## Not implemented

Deleting a failed VM or releasing its reservation, an image-retry UI, disk resize or
detach, cloud-init, extra NICs and disks, CPU overcommit settings, rebalancing, shared
network policies and NUMA or device-aware placement.

## Validation

Automated tests use libvirtpy's fake daemon (taught the few queries it lacks) with real
`qemu-img`, `bwrap` and the real agent executor. They cover blank and image provisioning,
template sizing, every refusal, concurrent requests that must not overbook a node, quota,
idempotency, scheduling order and normalization, recovery of failed and missing-image
tasks, maintenance, and isolation between projects.

The agent's provisioning was also run against a **real libvirt** (a throwaway private
`libvirtd` in session mode with a temporary directory pool and a bridge-mode network,
never your system libvirt): a blank VM and an image VM were defined stopped, the image
bytes were streamed into the volume and grown to 2 GiB, KVM was detected, and a replay
answered from the journal. The backend-to-agent path over TLS with a real image upload
and the browser form have not been run end to end.

## Cloud-init and data disks (Phase 6b)

`provision` and `schedule` also take `cloud_init` and `data_disks`.

**Cloud-init** is typed: a lowercase DNS `hostname` (1-63), a non-root `username`
(1-32, starting with a letter) and 1-8 plain OpenSSH **ed25519** public keys (an optional
comment is allowed; authorized-keys options, other key types and anything with a newline
are rejected; there are no passwords, scripts or free-form user data). It needs an image
or image-backed template whose OS has cloud-init with NoCloud and an SSH server; success
of the task proves host resources, not that the guest boots. The user gets passwordless
sudo, a locked password, key-only SSH and no root login. The VM id is the instance id.

The agent writes `user-data` and `meta-data` as JSON (valid YAML, so no input can escape
its value), builds a bounded ISO9660 volume labelled `cidata` with `xorriso` and a fixed
timestamp (a retry builds byte-identical media), creates a raw seed volume, streams the
media into it through libvirt and attaches it as a read-only SATA CD-ROM (`sda`). It
advertises `vm-cloud-init-v1` only with provisioning enabled and `xorriso` installed; the
backend refuses or skips nodes without it.

**Data disks** are 1-7 extra blank qcow2 disks (1-1024 GiB each) attached as `vdb`,
`vdc`, ... in request order.

The backend reserves one row per disk (`root`, `data` with a slot, `cloud_init` for a
1 MiB seed) in the same transaction, and placement counts the sum against the pool. All
of them stay reserved when provisioning fails, and become `READY` together on success. A
replay confirms an existing domain only if its disk targets are exactly the expected set.
Seed media and blank data volumes left by an interrupted attempt are replaced or reused
before the domain exists; nothing is deleted once a domain exists.

Verified against a real throwaway libvirtd: a VM with a root disk, two data disks and the
seed CD-ROM was defined stopped, the seed volume held a valid `cidata` ISO with both
documents, and a replay answered from the journal. A guest has not been booted from it
(the session libvirt offered no KVM), so cloud-init's effect inside a guest is untested.

Moved out of Phase 6b: retained root and seed disks exist only after VM deletion, so they
belong to Phase 7 (deletion, configuration, hardware); additional retained-disk
attachment and Ceph RBD identity/provisioning need `librados`, which is not installable
from PyPI, so they wait for a decision on how to ship it.
