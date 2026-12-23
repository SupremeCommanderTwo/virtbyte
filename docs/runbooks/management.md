# Configuring, force-stopping and deleting VMs

Phase 7 manages VMs the platform **created** (`origin = provisioned`). Adopted guests
keep only start and shutdown: the platform never rewrites or removes a definition it did
not make. Every command is admitted in one transaction (locks, generation check,
idempotency, audit) and carried out by a durable task; only the agent's verified answer
changes what the platform believes. All of these are platform-admin commands with CSRF
and, except rename, an `Idempotency-Key`.

## Host opt-ins

Each is separate and off by default, on top of guest actions and provisioning:

```text
VIRTBYTE_AGENT_ALLOW_FORCE_STOP=true        # vm-force-stop-v1
VIRTBYTE_AGENT_ALLOW_VM_DELETION=true       # vm-delete-v1
VIRTBYTE_AGENT_ALLOW_RETAINED_CLEANUP=true  # vm-retained-cleanup-v1
```

Configuration (`vm-configure-v1`, `vm-hardware-v1`) comes with provisioning. The backend
refuses a command whose capability the node does not advertise. A deleted VM stays bound
in the agent's journal and accepts nothing but cleanup.

## Commands (`/api/v1/projects/{p}/vms/{vm}/...`)

- `rename` `{expected_generation, display_name}`: the label only; the libvirt name and
  UUID never change. Immediate, no task.
- `force-stop` `{expected_generation, reason}`: libvirt destroy (pulling the plug; it can
  corrupt guest data). A reason is mandatory and audited. A graceful shutdown that is
  still waiting is replaced (`SUPERSEDED`: replaced intent, not proof it stopped).
- `configure` `{expected_generation, vcpus, memory_mib, hardware}`: needs a stopped
  guest (from the last scan). The **larger** of old and new size is reserved at once, so
  growth cannot overbook the project or the node; the exact new size replaces it when the
  agent confirms. The agent regenerates the whole definition from typed settings through
  the same builder as creation, and refuses a domain that is not exactly what the
  platform made (a disk or NIC it did not create).
- `delete` `{expected_generation, confirmation_name, disks}`: needs a stopped guest and the
  VM's exact shown name. `retain` removes the definition (and UEFI NVRAM) and keeps the
  volumes, still charged to the pool (`RETAINED`); `delete_owned` also removes the root,
  data and seed volumes the platform made (`RELEASED`). The agent refuses a running guest
  and a domain that references any disk the platform did not make. The VM row remains as a
  tombstone (`include_deleted=true`), so history and retained disks keep their owner;
  its quota and node capacity are released, and its name can be reused.
- `retained-disks/cleanup` `{expected_generation, confirmation_name}`: permanently
  deletes a deleted VM's retained volumes (`RELEASED`); needs the tombstone's generation
  from the disk list.

## Hardware profile

Typed choices only, applied at creation and by `configure`: firmware (`bios`, `efi`), CPU
mode (`default`, `host-model`, `host-passthrough`), NIC model (`virtio`, `e1000e`,
`rtl8139`), disk bus (`virtio`, `sata`, `scsi`) and cache, video (`default`, `virtio`,
`vga`, `qxl`, `none`), graphics (`vnc` on localhost, or `none`), memory balloon and a
virtio RNG. The seed CD-ROM is `sdz` so it never collides with a SATA/SCSI root. Every
definition now carries ACPI and APIC: real libvirt refuses UEFI without ACPI.

Not implemented from the Rust hardware catalogue (hardware v22-v30): custom CPU models and
features, NUMA and pinning, huge pages and memory backing, memory limits, MTU and queue
tuning, extra NICs, sound, input devices, TPM, template hardware defaults. They fit the
same profile and builder; each needs capability negotiation and real-host evidence.

## Not implemented

Reattaching a retained disk to another VM, deleting adopted guests, snapshots or managed
save state (libvirt's own refusal surfaces as a retryable error), a force-stop that does not
need the guest to be observed, and cleanup of a held `delete` task by an operator other than
the existing retry for start and shutdown.

## Validation

Automated tests cover the agent's lifecycle against libvirtpy's fake daemon (running
guests untouched, foreign disks refused, replays, journal fencing, opt-ins) and the backend
end to end with real `qemu-img`: reservations, quota and node checks, tombstones, retained
and released disks, supersession of a waiting shutdown, idempotency, concurrency and
authority.

A throwaway private libvirtd (never the system one) confirmed provisioning, `configure`
to EFI with SATA, `e1000e`, `host-model`, virtio video and RNG, `delete` with retain
(volumes kept), cleanup, `delete_owned`, and the journal refusing a start after deletion.
That run found that UEFI needs ACPI, now fixed. Force-stop on a *running* guest and
starting any guest were not run (that libvirt offered no KVM), so `destroy` is verified
only against the fake daemon.
