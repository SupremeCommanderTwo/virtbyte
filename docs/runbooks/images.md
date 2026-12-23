# Storage pools, immutable images and templates

## Storage pools

Each agent reports its libvirt storage pools (name, type, state, capacity, allocation,
available, target path) inside the hypervisor observation. The backend keeps the latest
scan per node in `storage_pools` and serves it at `GET /api/v1/storage/pools` (platform
admins; filters `cluster_id`, `node_id`, `type`). A failing pool query is reported as
`storage_error` and never hides the VMs; the previous pools stay (marked stale with the
node). A complete scan replaces the node's pools, including with none. Capacity is what
the host reports. It is **not** a reservation and a pool UUID is local to its host.

With storage administration enabled on the host, platform administrators can create
storage pools and browse, create, upload, clone, resize or delete volumes in the
**Storage pools** section. Disk image and ISO uploads can target an active libvirt
storage pool, and URL imports can be downloaded by the agent into the selected pool.

For compatibility, already configured backend artifact storage remains available for
existing artifacts and supported legacy uploads. Configure its directory through the
backend deployment settings where needed.

## Backend artifact directory configuration

```text
VIRTBYTE_IMAGE_DIR=/var/lib/virtbyte/images   # absolute; created 0700 if missing
VIRTBYTE_QEMU_IMG_PATH=/usr/bin/qemu-img
VIRTBYTE_BUBBLEWRAP_PATH=/usr/bin/bwrap
```

Install `qemu-img` (qemu-utils) and configure the appropriate sandbox mode. Native
installations can use `bubblewrap`. Container deployments use the Linux kernel sandbox
mode. The artifact directory must be private, owned by the backend user and a real
directory. Without `IMAGE_DIR`, legacy backend-directory uploads answer 503. Pool-backed uploads
use the selected host pool. PostgreSQL stores intent and metadata; the bytes live in
the directory, so back both up together. Multiple backend replicas need shared storage
for it.

## Backend artifact upload workflow

1. `POST /api/v1/projects/{p}/images` `{name, sha256, file_bytes}` (platform admin)
   reserves an `UPLOADING` version (202). Limits: 1 GiB per source, 64 versions and 8 GiB
   reserved per project (failed versions do not count).
2. `PUT .../images/{id}/content`, `application/octet-stream`, with the session and CSRF
   proof. The backend counts and hashes what it receives. A different length or checksum
   fails the version (`size_mismatch`, `checksum_mismatch`). A body that stops or exceeds
   5 minutes fails it too. At most two uploads run per process (429 otherwise). The
   browser hashes the file in 1 MiB chunks before streaming it.
3. The version becomes `PENDING`; the worker claims it (`VALIDATING`, fenced epoch and a
   15 minute lease, three attempts), runs `qemu-img` in the sandbox, and publishes `READY`
   with a descriptor (normalized artifact checksum, size, virtual size, source format) or
   `FAILED` with a safe `error_code`.

Validation refuses anything but raw and qcow2, backing files, encryption, external data
files, internal snapshots, dirty or corrupt images and virtual sizes over 128 GiB. A
qcow2 source is checked without repair, converted to a self-contained qcow2
(`compat=1.1`), inspected and checked again, hashed and synced; READY is committed only if
the claim's epoch is still current. READY does not prove the guest OS boots.

A `FAILED` version can be uploaded again with its reserved checksum and size; a `READY`
one is never overwritten (409). An upload whose lease expired is failed
(`upload_expired`) and a late uploader cannot publish. Paths in the database are relative
to the image directory and never appear in the API.

## The sandbox

In native bubblewrap mode, `qemu-img` runs under
`prlimit … bwrap --unshare-all --die-with-parent --new-session`, with `/usr` read-only,
only the workspace writable, no network, no `/home` or `/etc`, a cleared environment,
60 CPU seconds, a 3 GiB file-size limit, 64 descriptors, an 8 GiB address-space limit, a
deadline (default 300 s, whole process group killed) and a 1 MiB output cap. If the
sandbox cannot start the operation fails; there is no unconfined fallback.

Container mode uses Landlock filesystem restrictions, seccomp-bpf and resource limits.
Validation fails if the required confinement cannot be installed.

## Templates

`POST .../templates` (platform admin) takes `name`, `image_version_id`, `vcpus` (1-256),
`memory_mib` (64-1048576) and `disk_gib` (1-1024). The image must be READY in the same
project and the disk at least its virtual size. Templates are immutable (a database
trigger refuses UPDATE); change one by creating another. A project holds at most 128.
An optional `Idempotency-Key` (scoped to project and actor) returns the original template
on a retry and conflicts if the defaults differ. Typed hardware defaults come with VM
configuration. Lists accept `search` (literal, case-insensitive, names and ids; templates
also match the image id), `limit` and `after`; images also `ready_only`.

## Validation

The tests run real `qemu-img` and `bwrap`: normalization of raw and qcow2, every refusal
above, fencing of uploads and validations, limits, literal search, isolation between
projects, the sandbox hiding host files, the tool deadline, and the fail-closed start.
They are skipped where those tools are absent. The browser regression suite also covers
pool-based ISO uploads, URL import and volume workflows.
