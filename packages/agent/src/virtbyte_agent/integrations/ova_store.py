"""
OVA archive store for agent-side VM disk export with ElementTree OVF descriptors and SHA-256 manifests.
"""

import shutil
import tarfile
from pathlib import Path
from typing import Final
from uuid import UUID
from xml.etree import ElementTree as ET

from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.errors import LibvirtPyError

from virtbyte_agent.integrations.streaming import read_chunks
from virtbyte_contracts.commands import BackupDiskSpec, OvaExportSpec
from virtbyte_contracts.file_digest import sha256_file
from virtbyte_contracts.storage import OvaExportResult

__all__ = ["OvaError", "OvaStore"]

STREAM_CHUNK: Final[int] = 1 << 20
OVF_NS: Final[str] = "http://schemas.dmtf.org/ovf/envelope/1"
RASD_NS: Final[str] = "http://schemas.dmtf.org/wbem/wscim/1/cim-schema/2/CIM_ResourceAllocationSettingData"
VSSD_NS: Final[str] = "http://schemas.dmtf.org/wbem/wscim/1/cim-schema/2/CIM_VirtualSystemSettingData"


class OvaError(Exception):
    """
    Raised when OVA export packaging or archive retrieval fails.
    """


class OvaStore:
    """
    Exports VM disk volumes into downloadable ``.ova`` tar archives under a dedicated root directory.
    """

    def __init__(self, root: Path) -> None:
        """
        Initialise the OVA store root.

        :param root: directory where generated ``<export_id>.ova`` archives live.
        """
        self._root = root.resolve()

    def archive_path(self, export_id: UUID) -> Path:
        """
        Return the resolved path of an OVA archive inside the store.

        :param export_id: OVA export UUID.
        :return: The resolved path of an OVA archive inside the store.
        """
        return self._root / f"{export_id}.ova"

    def delete_export(self, export_id: UUID) -> None:
        """
        Remove an existing OVA archive; missing archives succeed cleanly.

        :param export_id: OVA export UUID.
        """
        self.archive_path(export_id).unlink(missing_ok=True)

    async def export_vm(self, client: AsyncLibvirtClient, vm_id: UUID, spec: OvaExportSpec) -> OvaExportResult:
        """
        Download a stopped VM's disks and bundle them with OVF XML and SHA-256 manifest into an OVA tar.

        :param client: connected libvirt client.
        :param vm_id: managed VM UUID.
        :param spec: typed OVA export specification.
        :raises OvaError: if libvirt export or packaging fails.
        """
        self._root.mkdir(parents=True, exist_ok=True)
        staging = self._root / f".tmp-{spec.export_id}"
        target = self.archive_path(spec.export_id)
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True, exist_ok=True)

        try:
            disk_files = await self._download_disks(client, staging, spec.disks)
            ovf_name = f"{spec.vm_name}.ovf"
            mf_name = f"{spec.vm_name}.mf"
            (staging / ovf_name).write_bytes(_build_ovf_xml(spec, disk_files))
            (staging / mf_name).write_text(_build_manifest(staging, [ovf_name, *disk_files.keys()]), encoding="utf-8")

            ordered = [ovf_name, mf_name, *disk_files.keys()]
            tmp_archive = self._root / f".archive-{spec.export_id}.ova"
            archive_sha, total_bytes = _write_tar(staging, ordered, tmp_archive)
            tmp_archive.replace(target)
        except OSError as error:
            raise OvaError(str(error)) from error
        finally:
            shutil.rmtree(staging, ignore_errors=True)

        return OvaExportResult(
            export_id=spec.export_id,
            vm_id=vm_id,
            filename=f"{spec.vm_name}.ova",
            total_bytes=total_bytes,
            sha256=archive_sha,
        )

    @staticmethod
    async def _download_disks(client: AsyncLibvirtClient, staging: Path, disks: list[BackupDiskSpec]) -> dict[str, int]:
        """
        Stream each VM disk volume into ``staging`` and return ``{filename: byte_size}``.

        :param client: libvirt client.
        :param staging: staging directory.
        :param disks: ordered disk descriptors.
        :raises OvaError: on libvirt stream failure.
        """
        sizes: dict[str, int] = {}
        for disk in sorted(disks, key=lambda d: (0 if d.role == "root" else 1, d.slot)):
            size = await _download_one(client, disk, staging / disk.volume_name)
            sizes[disk.volume_name] = size
        return sizes


async def _download_one(client: AsyncLibvirtClient, disk: BackupDiskSpec, dest: Path) -> int:
    """
    Download one libvirt pool volume into ``dest``.

    :param client: libvirt client.
    :param disk: disk descriptor.
    :param dest: local destination file.
    """
    total = 0
    try:
        stream = await client.download_pool_volume(disk.storage_pool_uuid, disk.volume_name)
        try:
            with dest.open("wb") as handle:
                async for chunk in read_chunks(stream.read, STREAM_CHUNK):
                    handle.write(chunk)
                    total += len(chunk)
        finally:
            await stream.close()
    except LibvirtPyError as error:
        raise OvaError(f"failed reading volume {disk.volume_name}: {error}") from error
    return total


def _build_ovf_xml(spec: OvaExportSpec, disk_sizes: dict[str, int]) -> bytes:
    """
    Build a DMTF OVF 1.0 ``Envelope`` XML document via ElementTree.

    :param spec: OVA export specification.
    :param disk_sizes: downloaded filenames and byte sizes.
    :return: A DMTF OVF 1.0 ``Envelope`` XML document via ElementTree.
    """
    ET.register_namespace("", OVF_NS)
    ET.register_namespace("rasd", RASD_NS)
    ET.register_namespace("vssd", VSSD_NS)
    envelope = ET.Element(f"{{{OVF_NS}}}Envelope")
    references = ET.SubElement(envelope, f"{{{OVF_NS}}}References")

    disk_section = ET.SubElement(envelope, f"{{{OVF_NS}}}DiskSection")
    ET.SubElement(disk_section, f"{{{OVF_NS}}}Info").text = "Virtual disk images"
    for index, (filename, byte_size) in enumerate(disk_sizes.items(), start=1):
        _add_ovf_disk(references, disk_section, index, (filename, byte_size))

    _add_virtual_system(envelope, spec)
    raw: bytes = ET.tostring(envelope, encoding="utf-8", xml_declaration=True)
    return raw


def _add_ovf_disk(references: ET.Element, disk_section: ET.Element, index: int, artifact: tuple[str, int]) -> None:
    """
    Append one OVF file reference and matching disk descriptor.

    :param references: file reference section.
    :param disk_section: disk descriptor section.
    :param index: sequential disk reference index.
    :param artifact: filename and byte size.
    """
    filename, byte_size = artifact
    file_id = f"file{index}"
    ET.SubElement(
        references,
        f"{{{OVF_NS}}}File",
        {f"{{{OVF_NS}}}href": filename, f"{{{OVF_NS}}}id": file_id, f"{{{OVF_NS}}}size": str(byte_size)},
    )
    ET.SubElement(
        disk_section,
        f"{{{OVF_NS}}}Disk",
        {
            f"{{{OVF_NS}}}diskId": f"vmdisk{index}",
            f"{{{OVF_NS}}}fileRef": file_id,
            f"{{{OVF_NS}}}capacity": str(byte_size),
            f"{{{OVF_NS}}}format": "http://www.qemu.org/specifications/qcow2",
        },
    )


def _add_virtual_system(envelope: ET.Element, spec: OvaExportSpec) -> None:
    """
    Append the ``VirtualSystem`` hardware summary element to the OVF envelope.

    :param envelope: parent OVF root element.
    :param spec: OVA export specification.
    """
    vs = ET.SubElement(envelope, f"{{{OVF_NS}}}VirtualSystem", {f"{{{OVF_NS}}}id": spec.vm_name})
    ET.SubElement(vs, f"{{{OVF_NS}}}Info").text = "A virtual machine"
    ET.SubElement(vs, f"{{{OVF_NS}}}Name").text = spec.vm_name
    hw = ET.SubElement(vs, f"{{{OVF_NS}}}VirtualHardwareSection")
    ET.SubElement(hw, f"{{{OVF_NS}}}Info").text = "Virtual hardware requirements"

    cpu_item = ET.SubElement(hw, f"{{{OVF_NS}}}Item")
    ET.SubElement(cpu_item, f"{{{RASD_NS}}}Description").text = "Number of Virtual CPUs"
    ET.SubElement(cpu_item, f"{{{RASD_NS}}}ElementName").text = f"{spec.vcpus} virtual CPU(s)"

    ET.SubElement(cpu_item, f"{{{RASD_NS}}}InstanceID").text = "1"
    ET.SubElement(cpu_item, f"{{{RASD_NS}}}ResourceType").text = "3"
    ET.SubElement(cpu_item, f"{{{RASD_NS}}}VirtualQuantity").text = str(spec.vcpus)

    mem_item = ET.SubElement(hw, f"{{{OVF_NS}}}Item")
    ET.SubElement(mem_item, f"{{{RASD_NS}}}Description").text = "Memory Size"
    ET.SubElement(mem_item, f"{{{RASD_NS}}}ElementName").text = f"{spec.memory_mib}MB of memory"

    ET.SubElement(mem_item, f"{{{RASD_NS}}}InstanceID").text = "2"
    ET.SubElement(mem_item, f"{{{RASD_NS}}}ResourceType").text = "4"
    ET.SubElement(mem_item, f"{{{RASD_NS}}}VirtualQuantity").text = str(spec.memory_mib)


def _build_manifest(staging: Path, filenames: list[str]) -> str:
    """
    Produce OVF SHA-256 ``.mf`` manifest lines for ``filenames``.

    :param staging: staging directory containing exported files.
    :param filenames: files to digest.
    """
    lines: list[str] = []
    for name in filenames:
        digest = sha256_file(staging / name)[0]
        lines.append(f"SHA256({name})= {digest}")
    return "\n".join(lines) + "\n"


def _write_tar(staging: Path, ordered: list[str], dest: Path) -> tuple[str, int]:
    """
    Write staged files in USTAR order to ``dest`` and return ``(sha256, byte_size)``.

    :param staging: directory containing OVF, manifest and disk files.
    :param ordered: archive member order (OVF first per DMTF spec).
    :param dest: output archive path.
    """
    with tarfile.open(dest, "w", format=tarfile.USTAR_FORMAT) as archive:
        for name in ordered:
            archive.add(staging / name, arcname=name)
    digest = sha256_file(dest)[0]
    return digest, dest.stat().st_size
