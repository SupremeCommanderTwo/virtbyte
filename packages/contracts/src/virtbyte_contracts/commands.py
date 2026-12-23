"""
Lifecycle commands the backend sends to an agent, and the agent's answers.

A command is identified by ``command_id``. The agent journals it, so sending the same
command again is safe: a finished command returns its recorded answer, and an
interrupted one is re-examined against the actual power state before acting again.
"""

import base64
import binascii
import re
from enum import StrEnum
from ipaddress import IPv4Address, IPv4Interface
from typing import Annotated, Final, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from virtbyte_contracts.observation import VmRuntimeState
from virtbyte_contracts.storage import SAFE_VOLUME_NAME, IsoSource

__all__ = [
    "BACKUP_KINDS",
    "LONG_COMMAND_KINDS",
    "MAX_DATA_DISKS",
    "MAX_EXTRA_NICS",
    "MAX_SEED_BYTES",
    "SNAPSHOT_KINDS",
    "AttachedDiskSpec",
    "BackupDiskSpec",
    "BackupSpec",
    "CleanupSpec",
    "CloudInitNetworkSpec",
    "CloudInitSpec",
    "CommandExecution",
    "CommandKind",
    "CommandOutcome",
    "CommandRequest",
    "CommandResponse",
    "ConfigureSpec",
    "CpuFeatureSpec",
    "DataDiskSpec",
    "DeletePolicy",
    "DeleteSpec",
    "DiskMoveSpec",
    "DiskResizeSpec",
    "ExtraNicProfile",
    "ExtraNicSpec",
    "FtConfigureSpec",
    "HardwareProfile",
    "HotPlugCpuMemSpec",
    "HotPlugDeviceSpec",
    "ImageSource",
    "LiveMigrateSpec",
    "OvaExportSpec",
    "ProvisionSpec",
    "SnapshotSpec",
    "VmCloneSpec",
]

MAX_STAGE: Final[int] = 64
MAX_MESSAGE: Final[int] = 256
MAX_EXTRA_NICS: Final[int] = 7
MAX_CPU_FEATURES: Final[int] = 32
MAX_INPUT_DEVICES: Final[int] = 6

type NicModel = Literal["virtio", "e1000e", "rtl8139"]
type InputDeviceKind = Literal["usb-tablet", "usb-mouse", "usb-keyboard", "virtio-tablet", "virtio-keyboard"]


class CommandKind(StrEnum):
    """
    What an agent is asked to do with one guest.
    """

    CLAIM = "claim"
    START = "start"
    SHUTDOWN = "shutdown"
    REBOOT = "reboot"
    FORCE_REBOOT = "force_reboot"
    PROVISION = "provision"
    FORCE_STOP = "force_stop"
    CONFIGURE = "configure"
    DELETE = "delete"
    CLEANUP = "cleanup"
    SNAPSHOT_CREATE = "snapshot_create"
    SNAPSHOT_REVERT = "snapshot_revert"
    SNAPSHOT_DELETE = "snapshot_delete"
    BACKUP_CREATE = "backup_create"
    BACKUP_RESTORE = "backup_restore"
    BACKUP_DELETE = "backup_delete"
    DISK_MOVE = "disk_move"
    OVA_EXPORT = "ova_export"
    HOT_PLUG_CPU_MEM = "hot_plug_cpu_mem"
    HOT_PLUG_DEVICE = "hot_plug_device"
    DISK_RESIZE = "disk_resize"
    VM_CLONE = "vm_clone"
    LIVE_MIGRATE = "live_migrate"
    FT_CONFIGURE = "ft_configure"


LONG_COMMAND_KINDS: Final = frozenset(
    {
        CommandKind.PROVISION,
        CommandKind.CONFIGURE,
        CommandKind.DELETE,
        CommandKind.CLEANUP,
        CommandKind.SNAPSHOT_CREATE,
        CommandKind.SNAPSHOT_REVERT,
        CommandKind.SNAPSHOT_DELETE,
        CommandKind.BACKUP_CREATE,
        CommandKind.BACKUP_RESTORE,
        CommandKind.BACKUP_DELETE,
        CommandKind.DISK_MOVE,
        CommandKind.OVA_EXPORT,
        CommandKind.VM_CLONE,
        CommandKind.LIVE_MIGRATE,
        CommandKind.DISK_RESIZE,
    }
)


class CommandOutcome(StrEnum):
    """
    How a command ended on the agent.
    """

    # The intent holds: for start the guest runs, for shutdown it is off.
    SUCCEEDED = "succeeded"
    # Refused for good: retrying the same command cannot change the answer.
    FAILED = "failed"
    # Not finished or not provable: libvirt failed, timed out or the guest has not
    # reacted yet. This never claims that nothing happened.
    RETRYABLE = "retryable"


class _Message(BaseModel):
    """
    Base of the command models: immutable and strict about unknown fields.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")


GIB: Final[int] = 1 << 30
SNAPSHOT_KINDS = (CommandKind.SNAPSHOT_CREATE, CommandKind.SNAPSHOT_REVERT, CommandKind.SNAPSHOT_DELETE)
BACKUP_KINDS = (CommandKind.BACKUP_CREATE, CommandKind.BACKUP_RESTORE, CommandKind.BACKUP_DELETE)
# The one spec field each kind of command that needs a spec carries.
SPEC_FIELD: dict[CommandKind, str] = {
    CommandKind.PROVISION: "provision",
    CommandKind.CONFIGURE: "configure",
    CommandKind.DELETE: "delete",
    CommandKind.CLEANUP: "cleanup",
    CommandKind.DISK_MOVE: "disk_move",
    CommandKind.OVA_EXPORT: "ova_export",
    CommandKind.HOT_PLUG_CPU_MEM: "hot_plug_cpu_mem",
    CommandKind.HOT_PLUG_DEVICE: "hot_plug_device",
    CommandKind.DISK_RESIZE: "disk_resize",
    CommandKind.VM_CLONE: "vm_clone",
    CommandKind.LIVE_MIGRATE: "live_migrate",
    CommandKind.FT_CONFIGURE: "ft_configure",
    **{kind: "snapshot" for kind in SNAPSHOT_KINDS},
    **{kind: "backup" for kind in BACKUP_KINDS},
}
SPEC_FIELDS = frozenset(SPEC_FIELD.values())
MAX_IMAGE_FILE = 2 * GIB
MAX_IMAGE_VIRTUAL = 128 * GIB


class ImageSource(_Message):
    """
    The cached image artifact a new disk is populated from.
    """

    sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    file_bytes: Annotated[int, Field(gt=0, le=MAX_IMAGE_FILE)]
    virtual_bytes: Annotated[int, Field(gt=0, le=MAX_IMAGE_VIRTUAL)]
    pool_uuid: UUID | None = None
    volume_name: SAFE_VOLUME_NAME | None = None


SSH_KEY_PATTERN = re.compile(r"^ssh-ed25519 ([A-Za-z0-9+/]{68})(?: ([\x21-\x7e ]{1,64}))?$")
MAX_DATA_DISKS: Final[int] = 7
MAX_SEED_BYTES: Final[int] = 1 << 20


class DeletePolicy(StrEnum):
    """
    What deleting a VM does with its disks.
    """

    RETAIN = "retain"
    DELETE_OWNED = "delete_owned"


class CpuFeatureSpec(_Message):
    """
    One explicit CPU feature policy override.
    """

    name: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")]
    policy: Literal["force", "require", "optional", "disable", "forbid"] = "require"


class ExtraNicProfile(_Message):
    """
    Typed settings of an additional NIC attached to the VM's approved network.
    """

    model: NicModel = "virtio"
    queues: Annotated[int, Field(ge=1, le=256)] | None = None
    mtu: Annotated[int, Field(ge=576, le=65535)] | None = None
    link_state: Literal["up", "down"] = "up"
    vlan_id: Annotated[int, Field(ge=1, le=4094)] | None = None
    security_group: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")] | None = None

    @model_validator(mode="after")
    def _queues_need_virtio(self) -> Self:
        """
        Reject multiqueue requests on non-virtio NIC models.

        :raises ValueError: if queues are set without virtio.
        """
        if self.queues is not None and self.model != "virtio":
            raise ValueError("multiqueue requires the virtio NIC model")
        return self


class HardwareProfile(_Message):
    """
    Typed virtual hardware covering CPU, memory, disks, networks and peripheral devices.
    """

    firmware: Literal["bios", "efi"] = "bios"
    cpu_mode: Literal["default", "host-model", "host-passthrough", "custom"] = "default"
    cpu_model_name: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$")] | None = None
    cpu_sockets: Annotated[int, Field(ge=1, le=64)] | None = None
    cpu_cores: Annotated[int, Field(ge=1, le=64)] | None = None
    cpu_threads: Annotated[int, Field(ge=1, le=64)] | None = None
    cpu_features: Annotated[list[CpuFeatureSpec], Field(max_length=MAX_CPU_FEATURES)] = Field(default_factory=list)
    cpuset: Annotated[str, StringConstraints(pattern=r"^[0-9]+([-,][0-9]+)*$", max_length=64)] | None = None
    numa_nodes: Annotated[int, Field(ge=1, le=8)] | None = None

    memory_backing: Literal["default", "anonymous", "memfd", "hugepages"] = "default"
    memory_access: Literal["default", "private", "shared"] = "default"
    memory_allocation: Literal["default", "immediate", "ondemand"] = "default"
    memory_nosharepages: bool = False
    memory_discard: bool = False
    memory_hard_limit_mib: Annotated[int, Field(ge=64, le=2_097_152)] | None = None
    memory_soft_limit_mib: Annotated[int, Field(ge=64, le=2_097_152)] | None = None
    memory_swap_hard_limit_mib: Annotated[int, Field(ge=64, le=2_097_152)] | None = None

    nic_model: NicModel = "virtio"
    nic_queues: Annotated[int, Field(ge=1, le=256)] | None = None
    nic_mtu: Annotated[int, Field(ge=576, le=65535)] | None = None
    extra_nics: Annotated[list[ExtraNicProfile], Field(max_length=MAX_EXTRA_NICS)] = Field(default_factory=list)

    disk_bus: Literal["virtio", "sata", "scsi"] = "virtio"
    disk_cache: Literal["default", "none", "writeback", "writethrough", "directsync"] = "default"
    disk_io: Literal["default", "threads", "native", "io_uring"] = "default"
    disk_discard: Literal["default", "unmap", "ignore"] = "default"

    boot_order: Annotated[list[Literal["hd", "cdrom", "network"]], Field(max_length=3)] = Field(default_factory=list)
    boot_menu: bool = False

    video: Literal["default", "virtio", "vga", "qxl", "none"] = "default"
    video_heads: Annotated[int, Field(ge=1, le=4)] = 1
    video_vram_kib: Annotated[int, Field(ge=4096, le=262_144)] | None = None
    graphics: Literal["vnc", "spice", "none"] = "vnc"
    serial_console: bool = False
    spice_clipboard: bool = True
    spice_filetransfer: bool = False
    usb_redirect: bool = False

    balloon: bool = True
    rng: bool = False
    rng_rate_bytes: Annotated[int, Field(ge=1, le=1_048_576)] | None = None
    rng_rate_period_ms: Annotated[int, Field(ge=1, le=60_000)] | None = None
    sound: Literal["none", "ich6", "ich9", "ac97", "usb", "virtio"] = "none"
    input_devices: Annotated[list[InputDeviceKind], Field(max_length=MAX_INPUT_DEVICES)] = Field(default_factory=list)
    tpm: Literal["none", "emulator-2.0"] = "none"
    watchdog: Literal["none", "i6300esb", "itco"] = "none"
    watchdog_action: Literal["reset", "shutdown", "poweroff", "pause", "none"] = "reset"
    panic: Literal["none", "isa"] = "none"

    @model_validator(mode="after")
    def _consistent_profile(self) -> Self:
        """
        Verify interdependent CPU, memory, NIC, video and device settings.

        :raises ValueError: if fields disagree.
        """
        _validate_cpu(self)
        _validate_memory_and_video(self)
        _validate_devices(self)
        return self


class AttachedDiskSpec(_Message):
    """
    A retained platform volume reattached to a VM as an extra disk.
    """

    disk_id: UUID
    source_vm_id: UUID
    pool_uuid: UUID
    volume_name: Annotated[str, StringConstraints(pattern=r"^virtbyte-[0-9a-f-]+-(root|data[0-9]+)\.qcow2$")]
    slot: Annotated[int, Field(ge=1, le=MAX_DATA_DISKS)]
    attachment_epoch: Annotated[int, Field(ge=1)]
    capacity_bytes: Annotated[int, Field(gt=0)]


class ExtraNicSpec(_Message):
    """
    One additional backend-allocated NIC carried to the agent.
    """

    slot: Annotated[int, Field(ge=1, le=MAX_EXTRA_NICS)]
    network_uuid: UUID
    mac: Annotated[str, StringConstraints(pattern=r"^52:54:00(:[0-9a-f]{2}){3}$")]
    model: NicModel = "virtio"
    queues: Annotated[int, Field(ge=1, le=256)] | None = None
    mtu: Annotated[int, Field(ge=576, le=65535)] | None = None
    link_state: Literal["up", "down"] = "up"
    vlan_id: Annotated[int, Field(ge=1, le=4094)] | None = None
    security_group: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")] | None = None

    @classmethod
    def from_profile(cls, slot: int, network_uuid: UUID, mac: str, profile: ExtraNicProfile) -> Self:
        """
        Resolve the hardware profile with its allocated network and MAC address.

        :param slot: allocated interface slot.
        :param network_uuid: approved network UUID.
        :param mac: allocated MAC address.
        :param profile: requested NIC settings.
        :return: The hardware profile with its allocated network and MAC address.
        """
        return cls(
            slot=slot,
            network_uuid=network_uuid,
            mac=mac,
            model=profile.model,
            queues=profile.queues,
            mtu=profile.mtu,
            link_state=profile.link_state,
            vlan_id=profile.vlan_id,
            security_group=profile.security_group,
        )


class ConfigureSpec(_Message):
    """
    The target configuration of a platform-created VM, or a media-only update.
    """

    vcpus: Annotated[int, Field(ge=1, le=256)]
    memory_mib: Annotated[int, Field(ge=64, le=1_048_576)]
    hardware: HardwareProfile
    storage_pool_uuid: UUID
    data_disk_count: Annotated[int, Field(ge=0, le=MAX_DATA_DISKS)]
    has_seed: bool
    attached_disks: Annotated[list[AttachedDiskSpec], Field(max_length=MAX_DATA_DISKS)] = Field(default_factory=list)
    extra_nics: Annotated[list[ExtraNicSpec], Field(max_length=MAX_EXTRA_NICS)] = Field(default_factory=list)
    iso: IsoSource | None = None
    owned_disk_pools: dict[str, UUID] = Field(default_factory=dict)
    # The agent changes only the CD-ROM when the backend has negotiated live media support.
    iso_only: bool = Field(default=False, exclude_if=lambda value: not value)

    @model_validator(mode="after")
    def _unique_slots(self) -> Self:
        """
        Ensure unique attached disk ids/slots and extra NIC slots.

        :raises ValueError: on duplicate slots or disk ids.
        """
        _validate_attachments_and_nics(self.attached_disks, self.extra_nics)
        return self


class DeleteSpec(_Message):
    """
    What to remove: the definition, and optionally the volumes the platform made.
    """

    policy: DeletePolicy
    storage_pool_uuid: UUID
    data_disk_count: Annotated[int, Field(ge=0, le=MAX_DATA_DISKS)]
    has_seed: bool
    attached_disks: Annotated[list[AttachedDiskSpec], Field(max_length=MAX_DATA_DISKS)] = Field(default_factory=list)
    extra_nics: Annotated[list[ExtraNicSpec], Field(max_length=MAX_EXTRA_NICS)] = Field(default_factory=list)
    has_iso: bool = False
    owned_disk_pools: dict[str, UUID] = Field(default_factory=dict)


class CleanupSpec(_Message):
    """
    Remove the retained volumes of an already deleted VM.
    """

    storage_pool_uuid: UUID
    data_disk_count: Annotated[int, Field(ge=0, le=MAX_DATA_DISKS)]
    has_seed: bool


class SnapshotSpec(_Message):
    """
    Which snapshot of a platform-made VM to create (offline or live), revert to or delete.

    The libvirt name is derived from the id, never taken from a user.
    """

    snapshot_id: UUID
    storage_pool_uuid: UUID
    data_disk_count: Annotated[int, Field(ge=0, le=MAX_DATA_DISKS)]
    has_seed: bool
    attached_disks: Annotated[list[AttachedDiskSpec], Field(max_length=MAX_DATA_DISKS)] = Field(default_factory=list)
    live: bool = False
    include_memory: bool = False
    quiesce: bool = False


class BackupDiskSpec(_Message):
    """
    One volume included in a VM backup export or restore operation.
    """

    role: Literal["root", "data"]
    slot: Annotated[int, Field(ge=0, le=MAX_DATA_DISKS)]
    storage_pool_uuid: UUID
    volume_name: Annotated[str, StringConstraints(pattern=r"^virtbyte-[0-9a-f-]+-(root|data[0-9]+)\.qcow2$")]
    sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")] | None = None
    size_bytes: Annotated[int, Field(gt=0)] | None = None


class BackupSpec(_Message):
    """
    Create, restore or delete a checksummed VM disk backup under the agent's backup store.
    """

    backup_id: UUID
    disks: Annotated[list[BackupDiskSpec], Field(max_length=MAX_DATA_DISKS + 1)] = Field(default_factory=list)
    verify_checksums: bool = True
    quiesce: bool = False


class CloudInitNetworkSpec(_Message):
    """
    Optional typed static IP / Netplan v2 first-boot configuration for the primary NIC.
    """

    dhcp4: bool = True
    addresses: Annotated[list[str], Field(max_length=4)] = Field(default_factory=list)
    gateway4: str | None = None
    nameservers: Annotated[list[str], Field(max_length=4)] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_ip_config(self) -> Self:
        """
        Validate IPv4 CIDR interface addresses, gateway and nameservers.

        :raises ValueError: if addressing fields are malformed or contradictory.
        """
        for addr in self.addresses:
            IPv4Interface(addr)
        if self.gateway4 is not None:
            IPv4Address(self.gateway4)
        for ns in self.nameservers:
            IPv4Address(ns)
        if not self.dhcp4 and not self.addresses:
            raise ValueError("static cloud-init network config requires at least one CIDR address")
        return self


class DataDiskSpec(_Message):
    """
    An extra blank disk, attached after the root disk in request order.
    """

    size_gib: Annotated[int, Field(ge=1, le=1024)]


class CloudInitSpec(_Message):
    """
    Typed first-boot configuration; there is no free-form user or vendor data.
    """

    hostname: Annotated[str, StringConstraints(pattern=r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")]
    username: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,31}$")]
    ssh_authorized_keys: Annotated[list[str], Field(min_length=1, max_length=8)]
    network: CloudInitNetworkSpec | None = None
    timezone: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_/+.-]{1,64}$")] | None = None
    dns_domain: Annotated[str, StringConstraints(pattern=r"^[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$")] | None = None
    ntp_servers: Annotated[
        list[Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9.:_-]{0,127}$")]],
        Field(max_length=4),
    ] = Field(default_factory=list)
    packages: Annotated[
        list[Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9.+_-]{1,64}$")]],
        Field(max_length=16),
    ] = Field(default_factory=list)

    @field_validator("ssh_authorized_keys")
    @classmethod
    def _plain_ed25519_keys(cls, keys: list[str]) -> list[str]:
        """
        Accept only bare OpenSSH Ed25519 public keys, with an optional comment.

        Authorized-keys options, other key types and private keys are refused.

        :param keys: the submitted keys.
        :raises ValueError: if one is not acceptable.
        """
        for key in keys:
            match = SSH_KEY_PATTERN.match(key)
            if match is None or not _is_ed25519_blob(match.group(1)):
                raise ValueError("only plain OpenSSH ed25519 public keys are accepted")
        return keys


class DiskMoveSpec(_Message):
    """
    Move an owned disk volume between two approved pools on the same node (offline or live Storage vMotion).
    """

    disk_id: UUID
    volume_name: Annotated[str, StringConstraints(pattern=r"^virtbyte-[0-9a-f-]+-(root|data[0-9]+)\.qcow2$")]
    source_pool_uuid: UUID
    target_pool_uuid: UUID
    capacity_bytes: Annotated[int, Field(gt=0)]
    configure: ConfigureSpec
    live: bool = False


class OvaExportSpec(_Message):
    """
    Export a stopped VM's disks and OVF metadata into a downloadable OVA tar archive.
    """

    export_id: UUID
    vm_name: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")]
    vcpus: Annotated[int, Field(ge=1, le=256)]
    memory_mib: Annotated[int, Field(ge=64, le=1_048_576)]
    disks: Annotated[list[BackupDiskSpec], Field(min_length=1, max_length=MAX_DATA_DISKS + 1)]


class HotPlugCpuMemSpec(_Message):
    """
    Online CPU and/or memory resize on a running VM.
    """

    vcpus: Annotated[int, Field(ge=1, le=256)] | None = None
    memory_mib: Annotated[int, Field(ge=64, le=1_048_576)] | None = None

    @model_validator(mode="after")
    def _at_least_one(self) -> Self:
        """
        Require at least one online sizing field to be specified.

        :raises ValueError: when both ``vcpus`` and ``memory_mib`` are ``None``.
        """
        if self.vcpus is None and self.memory_mib is None:
            raise ValueError("hot_plug_cpu_mem requires vcpus or memory_mib")
        return self


class HotPlugDeviceSpec(_Message):
    """
    Online or offline attach/detach of a data disk or extra NIC.
    """

    action: Literal["attach_disk", "detach_disk", "attach_nic", "detach_nic"]
    storage_pool_uuid: UUID | None = None
    volume_name: Annotated[str, StringConstraints(pattern=r"^virtbyte-[0-9a-f-]+-(root|data[0-9]+)\.qcow2$")] | None = (
        None
    )
    size_gib: Annotated[int, Field(ge=1, le=4096)] | None = None
    target_dev: Annotated[str, StringConstraints(pattern=r"^(vd|sd|hd)[a-z]$")] | None = None
    nic: ExtraNicSpec | None = None
    hardware: HardwareProfile = Field(default_factory=HardwareProfile)


class DiskResizeSpec(_Message):
    """
    Grow an owned virtual disk capacity (online via ``blockResize`` or offline via ``volResize``).
    """

    storage_pool_uuid: UUID
    volume_name: Annotated[str, StringConstraints(pattern=r"^virtbyte-[0-9a-f-]+-(root|data[0-9]+)\.qcow2$")]
    target_dev: Annotated[str, StringConstraints(pattern=r"^(vd|sd|hd)[a-z]$")]
    new_capacity_bytes: Annotated[int, Field(gt=0)]


class VmCloneSpec(_Message):
    """
    Clone an existing VM root volume (full copy or qcow2 linked clone) into a new domain.
    """

    source_vm_id: UUID
    source_root_volume: Annotated[str, StringConstraints(pattern=r"^virtbyte-[0-9a-f-]+-root\.qcow2$")]
    source_pool_uuid: UUID
    target_name: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")]
    target_pool_uuid: UUID
    network_uuid: UUID
    mac: Annotated[str, StringConstraints(pattern=r"^52:54:00(:[0-9a-f]{2}){3}$")]
    vcpus: Annotated[int, Field(ge=1, le=256)]
    memory_mib: Annotated[int, Field(ge=64, le=1_048_576)]
    disk_gib: Annotated[int, Field(ge=1, le=1024)]
    linked: bool = False
    hardware: HardwareProfile = Field(default_factory=HardwareProfile)


class LiveMigrateSpec(_Message):
    """
    Live migration parameters from source agent to a pinned target host agent (Slice 29).
    """

    target_node_id: UUID
    target_endpoint: Annotated[str, StringConstraints(min_length=1, max_length=512)]
    target_uri: Annotated[str, StringConstraints(min_length=1, max_length=512)]
    target_pin_sha256_hex: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    bandwidth_mbps: Annotated[int, Field(ge=0, le=100_000)] = 0
    max_downtime_ms: Annotated[int, Field(ge=10, le=60_000)] = 300
    post_copy: bool = False
    auto_converge: bool = True
    encrypted: bool = True
    shared_storage_verified: bool = False
    dry_run: bool = False


class FtConfigureSpec(_Message):
    """
    Fault tolerance (QEMU COLO lockstep) pairing action for a VM (Slice 31).
    """

    action: Literal["enable", "disable", "failover"]
    pair_id: UUID
    secondary_node_id: UUID
    secondary_endpoint: Annotated[str, StringConstraints(min_length=1, max_length=512)]
    replication_port: Annotated[int, Field(ge=1024, le=65_535)] = 9000
    checkpoint_interval_ms: Annotated[int, Field(ge=50, le=10_000)] = 250
    experimental_colo: bool = True


class ProvisionSpec(_Message):
    """
    Everything needed to create one stopped VM with root, optional data/attached disks and NICs.

    Inputs are typed and bounded; none is a path, bridge name, XML or command.
    """

    name: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")]
    vcpus: Annotated[int, Field(ge=1, le=256)]
    memory_mib: Annotated[int, Field(ge=64, le=1_048_576)]
    disk_gib: Annotated[int, Field(ge=1, le=1024)]
    storage_pool_uuid: UUID
    network_uuid: UUID
    mac: Annotated[str, StringConstraints(pattern=r"^52:54:00(:[0-9a-f]{2}){3}$")]
    image: ImageSource | None = None
    linked_clone: bool = False
    iso: IsoSource | None = None
    cloud_init: CloudInitSpec | None = None
    hardware: HardwareProfile = Field(default_factory=HardwareProfile)
    data_disks: Annotated[list[DataDiskSpec], Field(max_length=MAX_DATA_DISKS)] = Field(default_factory=list)
    attached_disks: Annotated[list[AttachedDiskSpec], Field(max_length=MAX_DATA_DISKS)] = Field(default_factory=list)
    extra_nics: Annotated[list[ExtraNicSpec], Field(max_length=MAX_EXTRA_NICS)] = Field(default_factory=list)

    @model_validator(mode="after")
    def _disk_holds_the_image(self) -> Self:
        """
        Require the root disk to hold the image's virtual size and valid media bounds.

        :raises ValueError: if it does not.
        """
        if self.image and self.image.virtual_bytes > self.disk_gib * GIB:
            raise ValueError("the disk is smaller than the image")
        if self.cloud_init and not self.image:
            raise ValueError("cloud-init needs an image that supports it")
        if len(self.data_disks) + len(self.attached_disks) > MAX_DATA_DISKS:
            raise ValueError("at most seven data and attached disks are allowed")
        return self


class CommandRequest(_Message):
    """
    One lifecycle command for one guest.
    """

    command_id: UUID
    kind: CommandKind
    node_id: UUID
    project_id: UUID
    vm_id: UUID
    libvirt_uuid: UUID
    # Strictly increases with each new intent for the VM; see the agent's journal.
    generation: Annotated[int, Field(ge=1)]
    deadline_unix_ms: Annotated[int, Field(gt=0)]
    browser_media_session_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    # Present exactly for a PROVISION command.
    provision: ProvisionSpec | None = None
    configure: ConfigureSpec | None = None
    delete: DeleteSpec | None = None
    cleanup: CleanupSpec | None = None
    snapshot: SnapshotSpec | None = None
    backup: BackupSpec | None = None
    disk_move: DiskMoveSpec | None = None
    ova_export: OvaExportSpec | None = None
    hot_plug_cpu_mem: HotPlugCpuMemSpec | None = None
    hot_plug_device: HotPlugDeviceSpec | None = None
    disk_resize: DiskResizeSpec | None = None
    vm_clone: VmCloneSpec | None = None
    live_migrate: LiveMigrateSpec | None = None
    ft_configure: FtConfigureSpec | None = None

    @model_validator(mode="after")
    def _spec_matches_kind(self) -> Self:
        """
        Require exactly the spec a kind needs, and no other.

        :raises ValueError: if the specs and the kind disagree.
        """
        if self.browser_media_session_id is not None and self.kind is not CommandKind.START:
            raise ValueError("a browser media session is valid only for a start command")

        given = {name for name in SPEC_FIELDS if getattr(self, name) is not None}
        needed = {SPEC_FIELD[self.kind]} if self.kind in SPEC_FIELD else set()
        if given != needed:
            raise ValueError("a command carries exactly the spec its kind needs")
        return self


class CommandResponse(_Message):
    """
    What the agent did and saw.
    """

    command_id: UUID
    outcome: CommandOutcome
    stage: Annotated[str, StringConstraints(min_length=1, max_length=MAX_STAGE)]
    observed_state: VmRuntimeState | None = None
    message: Annotated[str, StringConstraints(max_length=MAX_MESSAGE)] | None = None
    backup_bytes: Annotated[int, Field(ge=0)] | None = None
    backup_checksums: dict[str, str] | None = None
    ova_bytes: Annotated[int, Field(ge=0)] | None = None
    ova_sha256: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")] | None = None

    @model_validator(mode="after")
    def _failures_explain_themselves(self) -> Self:
        """
        Require a message with every failed or retryable outcome.

        :raises ValueError: if there is none.
        """
        if self.outcome is not CommandOutcome.SUCCEEDED and not self.message:
            raise ValueError("a command that did not succeed needs a message")
        return self


class CommandExecution(_Message):
    """
    Progress or the final answer of an asynchronously accepted command.
    """

    command_id: UUID
    state: Literal["queued", "executing", "finished"]
    response: CommandResponse | None = None

    @model_validator(mode="after")
    def _consistent_result(self) -> Self:
        """
        Require an answer only for completed commands and verify its identity.

        :raises ValueError: If execution state and response disagree.
        :return: Validated execution state.
        """
        if (self.state == "finished") != (self.response is not None):
            raise ValueError("only completed executions carry a command response")

        if self.response is not None and self.response.command_id != self.command_id:
            raise ValueError("command response identity does not match the execution")

        return self


def _validate_cpu(profile: HardwareProfile) -> None:
    """
    Validate CPU model, topology and feature consistency.

    :param profile: the hardware profile.
    :raises ValueError: on invalid combinations.
    """
    if profile.cpu_mode == "custom" and not profile.cpu_model_name:
        raise ValueError("custom CPU mode requires cpu_model_name")
    if profile.cpu_mode != "custom" and profile.cpu_model_name is not None:
        raise ValueError("cpu_model_name is valid only with custom CPU mode")

    if profile.cpu_features and profile.cpu_mode == "default":
        raise ValueError("CPU features require an explicit cpu_mode")

    feature_names = [f.name for f in profile.cpu_features]
    if len(set(feature_names)) != len(feature_names):
        raise ValueError("duplicate CPU feature names are not allowed")

    topology = (profile.cpu_sockets, profile.cpu_cores, profile.cpu_threads)
    if any(v is not None for v in topology) and any(v is None for v in topology):
        raise ValueError("cpu_sockets, cpu_cores and cpu_threads must all be set together")


def _validate_memory_and_video(profile: HardwareProfile) -> None:
    """
    Validate memory limits, boot order uniqueness and video VRAM power-of-two rules.

    :param profile: the hardware profile.
    :raises ValueError: on invalid settings.
    """
    soft, hard, swap = profile.memory_soft_limit_mib, profile.memory_hard_limit_mib, profile.memory_swap_hard_limit_mib
    if soft is not None and hard is not None and soft > hard:
        raise ValueError("memory_soft_limit_mib cannot exceed memory_hard_limit_mib")
    if hard is not None and swap is not None and hard > swap:
        raise ValueError("memory_hard_limit_mib cannot exceed memory_swap_hard_limit_mib")

    if len(set(profile.boot_order)) != len(profile.boot_order):
        raise ValueError("duplicate entries in boot_order are not allowed")

    vram = profile.video_vram_kib
    if vram is not None and vram & (vram - 1) != 0:
        raise ValueError("video_vram_kib must be a power of two")

    if (profile.video_heads > 1 or vram is not None) and profile.video == "none":
        raise ValueError("video heads and VRAM cannot be set when video is none")


def _validate_attachments_and_nics(attached: list[AttachedDiskSpec], extra_nics: list[ExtraNicSpec]) -> None:
    """
    Ensure attached retained disks and extra NICs use distinct slots and disk IDs.

    :param attached: attached disk specs.
    :param extra_nics: extra NIC specs.
    :raises ValueError: if slots or disk identities collide.
    """
    if len({d.disk_id for d in attached}) != len(attached) or len({d.slot for d in attached}) != len(attached):
        raise ValueError("duplicate disk_id or slot in attached_disks")
    if len({n.slot for n in extra_nics}) != len(extra_nics):
        raise ValueError("duplicate slot in extra_nics")


def _validate_devices(profile: HardwareProfile) -> None:
    """
    Validate NIC queues, RNG rate and peripheral device uniqueness.

    :param profile: the hardware profile.
    :raises ValueError: on invalid settings.
    """
    if profile.nic_queues is not None and profile.nic_model != "virtio":
        raise ValueError("multiqueue requires the virtio NIC model")

    if len(set(profile.input_devices)) != len(profile.input_devices):
        raise ValueError("duplicate input devices are not allowed")

    if (profile.rng_rate_bytes is not None or profile.rng_rate_period_ms is not None) and not profile.rng:
        raise ValueError("RNG rate limits require rng to be enabled")

    if profile.rng_rate_period_ms is not None and profile.rng_rate_bytes is None:
        raise ValueError("rng_rate_period_ms requires rng_rate_bytes")


def _is_ed25519_blob(encoded: str) -> bool:
    """
    Tell whether base64 text is an OpenSSH ed25519 public key blob.

    :param encoded: the second field of a public key line.
    """
    try:
        blob = base64.b64decode(encoded, validate=True)
    except binascii.Error, ValueError:
        return False
    prefix = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20"
    return blob.startswith(prefix) and len(blob) == len(prefix) + 32
