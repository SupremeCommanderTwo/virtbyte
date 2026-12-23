"""
Validation edge cases and OVA archive guard coverage across ``virtbyte_contracts``.
"""

from __future__ import annotations

import hashlib
import io
import tarfile
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from virtbyte_contracts import ova as ova_mod
from virtbyte_contracts.commands import (
    CloudInitNetworkSpec,
    CommandExecution,
    CommandKind,
    CommandOutcome,
    CommandRequest,
    CommandResponse,
    ConfigureSpec,
    CpuFeatureSpec,
    ExtraNicProfile,
    ExtraNicSpec,
    HardwareProfile,
    HotPlugCpuMemSpec,
    _is_ed25519_blob,
)
from virtbyte_contracts.networking import (
    HostBondCreateSpec,
    SecurityRuleSpec,
    VdsPortGroupSpec,
    VirtualNetworkCreateSpec,
)
from virtbyte_contracts.ova import parse_ova_archive
from virtbyte_contracts.storage import PoolUrlPullSpec, StoragePoolCreateSpec


@pytest.mark.parametrize(
    "kwargs",
    [
        {"name": "pg", "vlan_id": 10, "trunk_vlan_ids": [20]},
        {"name": "pg", "trunk_vlan_ids": [20], "native_vlan_id": 10},
        {"name": "pg", "trunk_vlan_ids": [20, 20]},
        {"name": "pg", "inbound_average_kbps": 1000, "inbound_peak_kbps": 500},
        {"name": "pg", "outbound_average_kbps": 1000, "outbound_peak_kbps": 500},
    ],
)
def test_vds_portgroup_rejects_inconsistent_vlans_or_qos(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        VdsPortGroupSpec.model_validate(kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"name": "net0", "forward_mode": "bridge"},
        {"name": "net0", "gateway_ip": "10.0.0.1"},
        {"name": "net0", "cidr": "10.0.0.0/31"},
        {"name": "net0", "cidr": "10.0.0.0/24", "gateway_ip": "10.0.1.1"},
        {"name": "net0", "cidr": "10.0.0.0/24", "dhcp_start": "10.0.0.10"},
        {"name": "net0", "cidr": "10.0.0.0/24", "dhcp_start": "10.0.0.20", "dhcp_end": "10.0.0.10"},
        {"name": "net0", "cidr": "10.0.0.0/24", "dhcp_start": "10.0.1.10", "dhcp_end": "10.0.1.20"},
    ],
)
def test_virtual_network_rejects_bad_addressing(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        VirtualNetworkCreateSpec.model_validate(kwargs)


def test_security_rule_and_bond_validation_errors() -> None:
    with pytest.raises(ValidationError, match="tcp or udp"):
        SecurityRuleSpec(direction="in", action="accept", protocol="icmp", port_start=80)

    with pytest.raises(ValidationError, match="port_start cannot exceed"):
        SecurityRuleSpec(direction="in", action="accept", protocol="tcp", port_start=443, port_end=80)

    with pytest.raises(ValidationError, match="unique"):
        HostBondCreateSpec(name="bond0", members=["eth0", "eth0"])

    with pytest.raises(ValidationError, match="own members"):
        HostBondCreateSpec(name="bond0", members=["bond0", "eth0"])


def test_storage_contract_validation_errors() -> None:
    with pytest.raises(ValidationError, match="clean absolute POSIX path"):
        StoragePoolCreateSpec(name="pool0", pool_type="dir", target_path="relative/path")

    with pytest.raises(ValidationError, match="NFS pools require"):
        StoragePoolCreateSpec(name="nfs0", pool_type="netfs", target_path="/mnt/nfs", source_host="nas.local")

    with pytest.raises(ValidationError, match="iSCSI pools require"):
        StoragePoolCreateSpec(
            name="iscsi0", pool_type="iscsi", target_path="/dev/disk/by-path", source_host="san.local"
        )

    with pytest.raises(ValidationError, match="LVM logical pools require"):
        StoragePoolCreateSpec(name="lvm1", pool_type="logical", target_path="/dev/vg0")
    assert True
    with pytest.raises(ValidationError, match="clean absolute POSIX path"):
        StoragePoolCreateSpec(name="pool0", pool_type="dir", target_path="relative/path")

    with pytest.raises(ValidationError, match="http:// or https://"):
        PoolUrlPullSpec(source_url="ftp://files.example.com/os.img", volume_name="os.img")


def test_command_contract_validation_errors() -> None:
    with pytest.raises(ValidationError, match="virtio NIC model"):
        ExtraNicProfile(model="e1000e", queues=2)

    with pytest.raises(ValidationError, match="at least one CIDR"):
        CloudInitNetworkSpec(dhcp4=False, addresses=[])

    with pytest.raises(ValidationError, match="vcpus or memory_mib"):
        HotPlugCpuMemSpec()

    with pytest.raises(ValidationError, match="start command"):
        CommandRequest(
            command_id=uuid4(),
            kind=CommandKind.CLAIM,
            node_id=uuid4(),
            project_id=uuid4(),
            vm_id=uuid4(),
            libvirt_uuid=uuid4(),
            generation=1,
            deadline_unix_ms=int(time.time() * 1000) + 1000,
            browser_media_session_id=uuid4(),
        )

    with pytest.raises(ValidationError, match="needs a message"):
        CommandResponse(command_id=uuid4(), outcome=CommandOutcome.FAILED, stage="run", message=None)

    cmd_id = uuid4()
    with pytest.raises(ValidationError, match="completed executions"):
        CommandExecution(command_id=cmd_id, state="finished", response=None)

    with pytest.raises(ValidationError, match="identity does not match"):
        CommandExecution(
            command_id=cmd_id,
            state="finished",
            response=CommandResponse(command_id=uuid4(), outcome=CommandOutcome.SUCCEEDED, stage="done"),
        )

    with pytest.raises(ValidationError, match="explicit cpu_mode"):
        HardwareProfile(cpu_features=[CpuFeatureSpec(name="aes")])

    with pytest.raises(ValidationError, match="all be set together"):
        HardwareProfile(cpu_sockets=2)

    with pytest.raises(ValidationError, match="video is none"):
        HardwareProfile(video="none", video_heads=2)

    with pytest.raises(ValidationError, match="extra_nics"):
        ConfigureSpec(
            vcpus=1,
            memory_mib=512,
            hardware=HardwareProfile(),
            storage_pool_uuid=uuid4(),
            data_disk_count=0,
            has_seed=False,
            extra_nics=[
                ExtraNicSpec(network_uuid=uuid4(), mac="52:54:00:00:00:02", slot=1),
                ExtraNicSpec(network_uuid=uuid4(), mac="52:54:00:00:00:03", slot=1),
            ],
        )

    assert not _is_ed25519_blob("!!!not-base64!!!")


def _make_tar(path: Path, entries: list[tuple[str, bytes]]) -> Path:
    with tarfile.open(path, "w") as archive:
        for name, data in entries:
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return path


def test_ova_extract_edge_cases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    empty_tar = _make_tar(tmp_path / "no-ovf.tar", [("disk.vmdk", b"abc")])
    with pytest.raises(ValueError, match="OVF descriptor"):
        parse_ova_archive(empty_tar, tmp_path / "e1")

    valid_ovf = (
        b'<Envelope xmlns="http://schemas.dmtf.org/ovf/envelope/1">'
        b'<References><File href="disk.vmdk"/></References>'
        b"<VirtualSystem><Name>app</Name><VirtualHardwareSection>"
        b"<Item><ResourceType>3</ResourceType><VirtualQuantity>bad</VirtualQuantity></Item>"
        b"<Item><ResourceType>3</ResourceType><VirtualQuantity>2</VirtualQuantity></Item>"
        b"<Item><ResourceType>4</ResourceType><VirtualQuantity>512</VirtualQuantity></Item>"
        b"</VirtualHardwareSection></VirtualSystem></Envelope>"
    )
    zero_disk = _make_tar(tmp_path / "zero.tar", [("vm.ovf", valid_ovf), ("disk.vmdk", b"")])
    with pytest.raises(ValueError, match="allowed upload size"):
        parse_ova_archive(zero_disk, tmp_path / "e2")

    mf_good = f"SHA256(disk.vmdk)= {hashlib.sha256(b'payload').hexdigest()}\n".encode()
    good_ova = _make_tar(
        tmp_path / "good.ova",
        [("vm.ovf", valid_ovf), ("disk.vmdk", b"payload"), ("vm.mf", mf_good)],
    )
    extracted = parse_ova_archive(good_ova, tmp_path / "e_ok")
    assert extracted.vcpus == 2
    assert extracted.memory_mib == 512

    missing_disk = _make_tar(tmp_path / "missing-disk.ova", [("vm.ovf", valid_ovf), ("other.vmdk", b"data")])
    with pytest.raises(ValueError, match="was not found"):
        parse_ova_archive(missing_disk, tmp_path / "e3")

    bad_xml = _make_tar(tmp_path / "badxml.ova", [("vm.ovf", b"<unclosed"), ("disk.vmdk", b"data")])
    with pytest.raises(ValueError, match="malformed OVF XML"):
        parse_ova_archive(bad_xml, tmp_path / "e4")

    no_ref_xml = _make_tar(
        tmp_path / "noref.ova",
        [("vm.ovf", b"<Envelope><References></References></Envelope>"), ("disk.vmdk", b"data")],
    )
    with pytest.raises(ValueError, match="no referenced disk file"):
        parse_ova_archive(no_ref_xml, tmp_path / "e5")

    with monkeypatch.context() as scoped:
        scoped.setattr(ova_mod, "MAX_TAR_MEMBERS", 1)
        with pytest.raises(ValueError, match="too many entries"):
            parse_ova_archive(good_ova, tmp_path / "e6")

    fake_archive = SimpleNamespace(extractfile=lambda _m: None)
    dummy_member = tarfile.TarInfo("vm.ovf")
    with pytest.raises(ValueError, match="cannot read OVA entry"):
        ova_mod._read_member_bytes(fake_archive, dummy_member)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="cannot extract"):
        ova_mod._extract_member_stream(fake_archive, dummy_member, tmp_path / "out.bin")  # type: ignore[arg-type]

    # Happy-path validators + OVA DTD & manifest mismatch
    VdsPortGroupSpec(
        name="pg-ok", trunk_vlan_ids=[10, 20], native_vlan_id=10, inbound_average_kbps=100, inbound_peak_kbps=200
    )
    VirtualNetworkCreateSpec(
        name="net-ok",
        forward_mode="nat",
        cidr="10.20.0.0/24",
        gateway_ip="10.20.0.1",
        dhcp_start="10.20.0.10",
        dhcp_end="10.20.0.50",
    )
    SecurityRuleSpec(direction="in", action="accept", protocol="tcp", port_start=80, port_end=80, cidr="10.0.0.0/8")
    HostBondCreateSpec(name="bond0", members=["eth0", "eth1"], ipv4_cidr="10.0.0.2/24")
    StoragePoolCreateSpec(
        name="nfs1",
        pool_type="netfs",
        target_path="/mnt/nfs",
        source_host="nas.local",
        source_path="/export",
        source_devices=["/dev/sda"],
    )
    StoragePoolCreateSpec(name="lvm1", pool_type="logical", target_path="/dev/vg0", source_name="vg0")
    PoolUrlPullSpec(source_url="https://example.com/os.img", volume_name="os.img")
    valid_id = uuid4()
    CommandExecution(
        command_id=valid_id,
        state="finished",
        response=CommandResponse(command_id=valid_id, outcome=CommandOutcome.SUCCEEDED, stage="done"),
    )
    bad_mf = b"SHA256(disk.vmdk)= " + b"0" * 64 + b"\n"
    mismatch_ova = _make_tar(
        tmp_path / "badmf.ova", [("vm.ovf", valid_ovf), ("disk.vmdk", b"payload"), ("vm.mf", bad_mf)]
    )
    with pytest.raises(ValueError, match="checksum mismatch"):
        parse_ova_archive(mismatch_ova, tmp_path / "e_mf")
    doctype_ova = _make_tar(tmp_path / "dtd.ova", [("vm.ovf", b"<!DOCTYPE foo><Envelope/>"), ("disk.vmdk", b"x")])
    with pytest.raises(ValueError, match="DOCTYPE"):
        parse_ova_archive(doctype_ova, tmp_path / "e_dtd")
