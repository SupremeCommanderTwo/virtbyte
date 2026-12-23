"""
Agent API v1 paths and the models it adds around observations.

Changes are additive only; a breaking change needs a new ``/vN`` prefix.
"""

from typing import Final

__all__ = [
    "BONDS_PATH",
    "CAPABILITY_ASYNC_COMMANDS",
    "CAPABILITY_BACKUP",
    "CAPABILITY_CLEANUP",
    "CAPABILITY_CLOUD_INIT",
    "CAPABILITY_CONFIGURE",
    "CAPABILITY_CONSOLE_SERIAL",
    "CAPABILITY_CONSOLE_SPICE",
    "CAPABILITY_DELETE",
    "CAPABILITY_DOMAIN_OBSERVATION",
    "CAPABILITY_EVENTS",
    "CAPABILITY_FAULT_TOLERANCE",
    "CAPABILITY_FORCE_STOP",
    "CAPABILITY_GUEST_AGENT",
    "CAPABILITY_HARDWARE",
    "CAPABILITY_HOST_DEVICES",
    "CAPABILITY_HOST_LIFECYCLE",
    "CAPABILITY_IMAGES",
    "CAPABILITY_ISO_HOTSWAP",
    "CAPABILITY_LIVE_MIGRATION",
    "CAPABILITY_NETWORK_ADMIN",
    "CAPABILITY_ONLINE_OPS",
    "CAPABILITY_PROVISIONING",
    "CAPABILITY_REBOOT",
    "CAPABILITY_RETAINED_DISKS",
    "CAPABILITY_SNAPSHOT",
    "CAPABILITY_STORAGE_ADMIN",
    "CAPABILITY_VM_ACTIONS",
    "COMMANDS_PATH",
    "COMMAND_EXECUTIONS_PATH",
    "DISK_IO_TUNE_PATH",
    "DISK_RECLAIM_PATH",
    "DOMAIN_OBSERVATIONS_PATH",
    "EVENTS_PATH",
    "EVENTS_STREAM_PATH",
    "FLOATING_IPS_PATH",
    "GUEST_AGENT_PATH",
    "HOST_DEVICES_PATH",
    "HOST_EVACUATE_PATH",
    "HOST_FENCE_PATH",
    "HOST_MIGRATION_PREPARE_PATH",
    "HOST_PATCH_PATH",
    "HOST_SECRETS_PATH",
    "IMAGES_PATH",
    "NETWORKS_PATH",
    "OBSERVATION_PATH",
    "OVA_PATH",
    "SCREENSHOT_PATH",
    "SECURITY_GROUPS_PATH",
    "STORAGE_POOLS_PATH",
    "STORAGE_SOURCES_PATH",
]

# ``GET`` returns a :class:`virtbyte_contracts.observation.NodeObservation`.
OBSERVATION_PATH: Final[str] = "/v1/observation"
DOMAIN_OBSERVATIONS_PATH: Final[str] = "/v1/domain-observations"
CAPABILITY_DOMAIN_OBSERVATION: Final[str] = "vm-domain-observation-v1"

# ``POST`` takes a :class:`virtbyte_contracts.commands.CommandRequest` and returns a
# :class:`virtbyte_contracts.commands.CommandResponse`. Only agents that advertise
# ``CAPABILITY_VM_ACTIONS`` serve it.
COMMANDS_PATH: Final[str] = "/v1/commands"
COMMAND_EXECUTIONS_PATH: Final[str] = "/v1/command-executions"
CAPABILITY_ASYNC_COMMANDS: Final[str] = "vm-async-commands-v1"

# Listed in an observation by an agent whose operator allowed it to change guests.
CAPABILITY_VM_ACTIONS: Final[str] = "vm-actions-v1"

# Listed by an agent that may create domains and volumes on approved pools and networks.
CAPABILITY_PROVISIONING: Final[str] = "vm-provision-v1"

# Listed by an agent that accepts image uploads into its private cache.
CAPABILITY_IMAGES: Final[str] = "vm-image-v1"

# ``HEAD``/``PUT`` ``{IMAGES_PATH}/{sha256}``: the cache of image artifacts. A ``PUT``
# body is the raw file; the agent verifies its length and SHA-256 before keeping it.
IMAGES_PATH: Final[str] = "/v1/images"

# Listed by a provisioning agent that can build NoCloud seed media (needs xorriso).
CAPABILITY_CLOUD_INIT: Final[str] = "vm-cloud-init-v1"

# Listed by a provisioning agent that can redefine a stopped VM's hardware.
CAPABILITY_CONFIGURE: Final[str] = "vm-configure-v1"
CAPABILITY_HARDWARE: Final[str] = "vm-hardware-v1"

# Each needs its own host opt-in, in addition to guest actions.
CAPABILITY_FORCE_STOP: Final[str] = "vm-force-stop-v1"
CAPABILITY_REBOOT: Final[str] = "vm-reboot-v1"
CAPABILITY_DELETE: Final[str] = "vm-delete-v1"
CAPABILITY_CLEANUP: Final[str] = "vm-retained-cleanup-v1"

# Reattaching retained disks to another VM using the agent ownership ledger.
CAPABILITY_RETAINED_DISKS: Final[str] = "vm-retained-disks-v1"

# Offline (stopped-VM) internal snapshots; needs its own host opt-in.
CAPABILITY_SNAPSHOT: Final[str] = "vm-snapshot-v1"

# VM disk backup export/restore to an agent backup store; needs its own host opt-in.
CAPABILITY_BACKUP: Final[str] = "vm-backup-v1"

# Host virtual network (bridges, VLANs, NAT/isolated) & nwfilter security group management.
CAPABILITY_NETWORK_ADMIN: Final[str] = "host-network-v1"
NETWORKS_PATH: Final[str] = "/v1/networks"
SECURITY_GROUPS_PATH: Final[str] = "/v1/security-groups"
BONDS_PATH: Final[str] = "/v1/bonds"
FLOATING_IPS_PATH: Final[str] = "/v1/floating-ips"

# Host storage pool lifecycle (dir/NFS/iSCSI/LVM), datastore volume browser and OVA export.
CAPABILITY_STORAGE_ADMIN: Final[str] = "host-storage-v1"
STORAGE_POOLS_PATH: Final[str] = "/v1/storage/pools"
STORAGE_SOURCES_PATH: Final[str] = "/v1/storage/sources"
DISK_IO_TUNE_PATH: Final[str] = "/v1/storage/io-tune"
DISK_RECLAIM_PATH: Final[str] = "/v1/storage/reclaim"
HOST_SECRETS_PATH: Final[str] = "/v1/storage/secrets"
OVA_PATH: Final[str] = "/v1/storage/ova"

# Online VM operations: hot-plug CPU/memory/NIC/disk, disk grow, disk detach, clone, live memory snapshot.
CAPABILITY_ONLINE_OPS: Final[str] = "vm-online-ops-v1"
CAPABILITY_ISO_HOTSWAP: Final[str] = "vm-iso-hotswap-v1"

# Additional console protocols: serial console stream and SPICE display with clipboard/USB redirection.
CAPABILITY_CONSOLE_SERIAL: Final[str] = "vm-console-serial-v1"
CAPABILITY_CONSOLE_SPICE: Final[str] = "vm-console-spice-v1"

# Host lifecycle: real VM drain/evacuation on maintenance and host patch orchestration.
CAPABILITY_HOST_LIFECYCLE: Final[str] = "host-lifecycle-v1"
HOST_EVACUATE_PATH: Final[str] = "/v1/host/evacuate"
HOST_PATCH_PATH: Final[str] = "/v1/host/patches"

# Live migration, HA fencing, and experimental fault tolerance (Slices 29-31).
CAPABILITY_LIVE_MIGRATION: Final[str] = "vm-live-migration-v1"
CAPABILITY_FAULT_TOLERANCE: Final[str] = "vm-fault-tolerance-v1"
HOST_MIGRATION_PREPARE_PATH: Final[str] = "/v1/host/migration/prepare"
HOST_FENCE_PATH: Final[str] = "/v1/host/fence"

# QEMU Guest Agent inspection, filesystem freeze/thaw, SSH key injection, and password reset.
CAPABILITY_GUEST_AGENT: Final[str] = "vm-guest-agent-v1"
GUEST_AGENT_PATH: Final[str] = "/v1/vms"
SCREENSHOT_PATH: Final[str] = "/v1/vms"

# Host PCI/USB node device discovery, VFIO detach/reattach, and VM hostdev passthrough.
CAPABILITY_HOST_DEVICES: Final[str] = "host-devices-v1"
HOST_DEVICES_PATH: Final[str] = "/v1/host-devices"

# Real-time hypervisor domain event feed and SSE stream over pinned mTLS.
CAPABILITY_EVENTS: Final[str] = "hypervisor-events-v1"
EVENTS_PATH: Final[str] = "/v1/events"
EVENTS_STREAM_PATH: Final[str] = "/v1/events/stream"
