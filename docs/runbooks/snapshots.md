# Snapshots

Phase 10 adds **offline snapshots** of stopped, platform-created VMs. Live (running-VM)
snapshots, memory state, external snapshots, backups, live migration, HA and LDAP/SAML
sign-in are *not* built; see the end.

## What a snapshot is

An internal snapshot of the VM's qcow2 disks (root and data) plus libvirt's inactive
definition, taken while the guest is **powered off**. The seed CD-ROM is excluded. No memory
image is involved, so nothing has to be coordinated with a running QEMU. A snapshot is a
point in the disks' own history: it takes pool space as the disks diverge from it, and this
platform does not charge that to any quota (the pool's reported free space shows it).

Because libvirt restores the *whole definition* on revert, the platform records the VM's
vCPUs, memory and hardware profile with each snapshot, and applies them when the agent
confirms a revert.

## Enable a host

```text
VIRTBYTE_AGENT_ALLOW_SNAPSHOTS=true     # advertises vm-snapshot-v1
```

A separate opt-in on top of guest actions and provisioning, like force-stop and deletion.

## API (platform admins; `Idempotency-Key`, CSRF and the VM's `expected_generation`)

- `GET /api/v1/projects/{p}/vms/{vm}/snapshots`: list, oldest first (any project member).
- `POST .../snapshots` `{name, description?}`: queue a snapshot. The VM must be a live,
  platform-created VM whose last scan shows it stopped, with no unfinished task. Names are
  unique per VM ignoring case; at most 10 per VM.
- `POST .../snapshots/{id}/revert` `{confirmation_name}`: queue a return to a READY snapshot.
  The snapshot's exact name is typed to confirm; everything written since is lost. The larger
  of the current and the snapshot's size is reserved at once (project quota and node capacity
  are checked), and the exact size applies when the agent confirms.
- `POST .../snapshots/{id}/delete`: queue deletion of a READY or FAILED snapshot.

Each answers `202` with a task; acceptance is not completion. States: `CREATING`, `READY`,
`FAILED` (the agent refused, with its reason), `DELETING`. A failed deletion returns to `READY`
with the error; a deleted snapshot disappears. Deleting the VM removes its snapshot records
and, with `delete_owned`, the disks that hold the data.

## The agent

The libvirt name is `vbsnap-<snapshot id>`, never user text. The agent refuses a running
guest, a domain that references a disk the platform did not make, and an unapproved pool.
Creating a snapshot that already exists, and deleting one that is gone, are successes, so a
resent command finishes instead of failing. libvirt's own refusals (an unsupported disk, an
invalid state) are reported as permanent failures with its message, not retried. VM deletion
now passes libvirt's "remove snapshot metadata" flag, without which libvirt refuses to undefine a
VM that has snapshots.

## Verified

Automated tests cover the agent against libvirtpy's fake daemon (create, revert, delete,
replays, running and foreign-disk refusals, the opt-in) and the backend end to end: states,
names, the limit, stale generations, idempotency, concurrent creates, reverting the recorded
size and hardware, capacity for a larger revert, failed create and delete, deleting the VM, the
capability and authority.

On a throwaway private libvirtd, a stopped VM with a data disk was snapshotted, **reconfigured
from 1 to 2 vCPUs, then reverted: libvirt brought the definition back to 1 vCPU**, which is what
the recorded configuration mirrors. The snapshot was deleted, a second one was taken, and
deleting the VM with that snapshot present succeeded. An earlier probe showed offline snapshots
also work for a UEFI domain with the seed CD-ROM excluded.

## Not built

- **Live snapshots** and memory state; external (overlay) snapshots; snapshot trees in the UI
  (parent/child exists in libvirt but is flat here).
- **Backups**: copying disks out to a store, retention and restore.
- **Live migration and HA**: they need shared storage, fencing and failure detection that one
  machine cannot show.
- **LDAP and SAML** sign-in next to OIDC.
- A quota for snapshot space, and a project-operator (non-admin) snapshot permission.
