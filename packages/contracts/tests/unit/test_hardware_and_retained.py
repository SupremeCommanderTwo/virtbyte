"""
Extended hardware catalogue and retained-disk wire contract validation.
"""

from uuid import uuid4

import pytest
from pydantic import ValidationError

from virtbyte_contracts.commands import (
    MAX_DATA_DISKS,
    MAX_EXTRA_NICS,
    AttachedDiskSpec,
    CommandKind,
    ConfigureSpec,
    CpuFeatureSpec,
    DataDiskSpec,
    ExtraNicProfile,
    ExtraNicSpec,
    HardwareProfile,
    ProvisionSpec,
)


def test_hardware_profile_accepts_full_slice11_catalogue() -> None:
    profile = HardwareProfile(
        firmware="efi",
        cpu_mode="custom",
        cpu_model_name="Skylake-Server",
        cpu_sockets=1,
        cpu_cores=2,
        cpu_threads=2,
        cpu_features=[CpuFeatureSpec(policy="require", name="vmx")],
        cpuset="0-3",
        numa_nodes=2,
        memory_backing="memfd",
        memory_access="shared",
        memory_allocation="immediate",
        memory_nosharepages=True,
        memory_discard=True,
        memory_soft_limit_mib=1024,
        memory_hard_limit_mib=2048,
        memory_swap_hard_limit_mib=4096,
        nic_model="virtio",
        nic_queues=4,
        nic_mtu=9000,
        extra_nics=[ExtraNicProfile(model="e1000e", link_state="down")],
        disk_bus="scsi",
        disk_cache="none",
        disk_io="io_uring",
        disk_discard="unmap",
        boot_order=["cdrom", "hd"],
        boot_menu=True,
        video="virtio",
        video_heads=2,
        video_vram_kib=65536,
        graphics="vnc",
        balloon=True,
        rng=True,
        rng_rate_bytes=1024,
        rng_rate_period_ms=100,
        sound="ich9",
        input_devices=["usb-tablet", "virtio-keyboard"],
        tpm="emulator-2.0",
        watchdog="i6300esb",
        watchdog_action="poweroff",
        panic="isa",
    )

    assert profile.cpu_model_name == "Skylake-Server"
    assert len(profile.extra_nics) == 1


@pytest.mark.parametrize(
    "kwargs",
    [
        {"cpu_mode": "custom", "cpu_model_name": None},
        {"cpu_mode": "host-model", "cpu_model_name": "Skylake-Server"},
        {"cpu_sockets": 2, "cpu_cores": 2},
        {"memory_soft_limit_mib": 4096, "memory_hard_limit_mib": 2048},
        {"memory_hard_limit_mib": 4096, "memory_swap_hard_limit_mib": 2048},
        {"nic_model": "e1000e", "nic_queues": 2},
        {"video": "none", "video_heads": 2},
        {"video": "none", "video_vram_kib": 16384},
        {"rng": False, "rng_rate_bytes": 1024},
        {"rng": True, "rng_rate_period_ms": 100},
        {"boot_order": ["hd", "hd"]},
        {"input_devices": ["usb-tablet", "usb-tablet"]},
        {"extra_nics": [ExtraNicProfile() for _ in range(MAX_EXTRA_NICS + 1)]},
    ],
)
def test_inconsistent_hardware_profile_is_rejected(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        HardwareProfile(**kwargs)


def test_provision_spec_bounds_combined_owned_and_attached_disks() -> None:
    pool_uuid = uuid4()
    attached = [
        AttachedDiskSpec(
            disk_id=uuid4(),
            source_vm_id=uuid4(),
            pool_uuid=pool_uuid,
            volume_name=f"virtbyte-{uuid4()}-data{slot}.qcow2",
            slot=slot,
            attachment_epoch=1,
            capacity_bytes=1 << 30,
        )
        for slot in range(1, MAX_DATA_DISKS + 1)
    ]

    with pytest.raises(ValidationError):
        ProvisionSpec(
            name="vm1",
            vcpus=2,
            memory_mib=2048,
            disk_gib=20,
            storage_pool_uuid=pool_uuid,
            network_uuid=uuid4(),
            mac="52:54:00:11:22:33",
            data_disks=[DataDiskSpec(size_gib=10)],
            attached_disks=attached,
        )


def test_configure_spec_rejects_duplicate_nic_slots() -> None:
    with pytest.raises(ValidationError):
        ConfigureSpec(
            vcpus=2,
            memory_mib=2048,
            hardware=HardwareProfile(),
            storage_pool_uuid=uuid4(),
            data_disk_count=0,
            has_seed=False,
            extra_nics=[
                ExtraNicSpec(slot=1, network_uuid=uuid4(), mac="52:54:00:00:00:01"),
                ExtraNicSpec(slot=1, network_uuid=uuid4(), mac="52:54:00:00:00:02"),
            ],
        )


def test_command_kind_configure_exists() -> None:
    assert CommandKind.CONFIGURE.value == "configure"
