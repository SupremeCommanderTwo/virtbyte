"""
Pure domain tests for Slice 21 storage policies and safe OVA archive / OVF parsing.
"""

import hashlib
import io
import tarfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from virtbyte_backend.domain.storage import apply_policy_defaults, parse_ova_archive, pool_matches_policy
from virtbyte_contracts.commands import HardwareProfile


def _make_ova(path: Path, members: list[tuple[str, bytes]]) -> None:
    with tarfile.open(path, "w", format=tarfile.USTAR_FORMAT) as tf:
        for name, data in members:
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))


def _valid_ovf(*, vm_name: str = "app-appliance", vcpus: int = 4, memory_mib: int = 4096) -> bytes:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<Envelope xmlns="http://schemas.dmtf.org/ovf/envelope/1"'
        ' xmlns:rasd="http://schemas.dmtf.org/wbem/wscim/1/cim-schema/2/CIM_ResourceAllocationSettingData">'
        '<References><File href="disk0.qcow2" id="file1" size="128"/></References>'
        f'<VirtualSystem ovf:id="{vm_name}" xmlns:ovf="http://schemas.dmtf.org/ovf/envelope/1">'
        f"<Name>{vm_name}</Name>"
        "<VirtualHardwareSection>"
        f"<Item><rasd:ResourceType>3</rasd:ResourceType><rasd:VirtualQuantity>{vcpus}</rasd:VirtualQuantity></Item>"
        f"<Item><rasd:ResourceType>4</rasd:ResourceType><rasd:VirtualQuantity>{memory_mib}</rasd:VirtualQuantity></Item>"
        "</VirtualHardwareSection></VirtualSystem></Envelope>"
    ).encode()


def test_storage_policy_pool_matching_and_hardware_defaults() -> None:
    assert pool_matches_policy("netfs", ["netfs", "dir"]) is True
    assert pool_matches_policy("logical", ["netfs", "dir"]) is False
    assert pool_matches_policy("iscsi", []) is True

    default_hw = HardwareProfile()
    updated = apply_policy_defaults(default_hw, disk_cache="none", disk_discard="unmap")
    assert updated.disk_cache == "none"
    assert updated.disk_discard == "unmap"

    explicit_hw = HardwareProfile(disk_cache="writeback")
    preserved = apply_policy_defaults(explicit_hw, disk_cache="none", disk_discard="unmap")
    assert preserved.disk_cache == "writeback"
    assert preserved.disk_discard == "unmap"


def test_parse_ova_archive_extracts_disk_and_verifies_manifest(tmp_path: Path) -> None:
    disk_bytes = b"QCOW2-FAKE-DISK-PAYLOAD" * 8
    disk_sha = hashlib.sha256(disk_bytes).hexdigest()
    ovf_bytes = _valid_ovf()
    ovf_sha = hashlib.sha256(ovf_bytes).hexdigest()
    mf_bytes = f"SHA256(appliance.ovf)= {ovf_sha}\nSHA256(disk0.qcow2)= {disk_sha}\n".encode()

    ova = tmp_path / "good.ova"
    _make_ova(ova, [("appliance.ovf", ovf_bytes), ("appliance.mf", mf_bytes), ("disk0.qcow2", disk_bytes)])
    result = parse_ova_archive(ova, tmp_path / "extract")

    assert result.name == "app-appliance"
    assert result.vcpus == 4
    assert result.memory_mib == 4096
    assert result.disk_sha256 == disk_sha
    assert result.disk_bytes == len(disk_bytes)
    assert result.disk_path.read_bytes() == disk_bytes
    assert ET.fromstring(ovf_bytes).tag.endswith("Envelope")


def test_parse_ova_archive_rejects_traversal_doctype_and_bad_checksum(tmp_path: Path) -> None:
    disk_bytes = b"disk-bytes"
    ovf_bytes = _valid_ovf()

    bad_traversal = tmp_path / "traversal.ova"
    _make_ova(bad_traversal, [("../evil.ovf", ovf_bytes), ("disk0.qcow2", disk_bytes)])
    with pytest.raises(ValueError, match="unsafe OVA tar member"):
        parse_ova_archive(bad_traversal, tmp_path / "ext1")

    bad_dtd = tmp_path / "dtd.ova"
    dtd_ovf = b'<!DOCTYPE foo [<!ENTITY xxe "bad">]>' + ovf_bytes
    _make_ova(bad_dtd, [("app.ovf", dtd_ovf), ("disk0.qcow2", disk_bytes)])
    with pytest.raises(ValueError, match="DOCTYPE"):
        parse_ova_archive(bad_dtd, tmp_path / "ext2")

    bad_mf = tmp_path / "mf.ova"
    _make_ova(
        bad_mf,
        [("app.ovf", ovf_bytes), ("app.mf", b"SHA256(disk0.qcow2)= " + b"0" * 64 + b"\n"), ("disk0.qcow2", disk_bytes)],
    )
    with pytest.raises(ValueError, match="checksum mismatch"):
        parse_ova_archive(bad_mf, tmp_path / "ext3")
