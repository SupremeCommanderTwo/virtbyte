"""
Safe OVA tar archive, OVF descriptor XML, and ``.mf`` manifest parsing shared by backend and agent.
"""

import hashlib
import tarfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Final
from xml.etree import ElementTree as ET

__all__ = [
    "MAX_OVA_BYTES",
    "MAX_OVF_BYTES",
    "OvaExtractResult",
    "parse_ova_archive",
]

MAX_OVA_BYTES: Final[int] = 2 << 30
MAX_OVF_BYTES: Final[int] = 1 << 20
MAX_TAR_MEMBERS: Final[int] = 32
DEFAULT_VCPUS: Final[int] = 2
DEFAULT_MEMORY_MIB: Final[int] = 2048
MIN_MEMORY_MIB: Final[int] = 64
MIB: Final[int] = 1 << 20


@dataclass(frozen=True, slots=True)
class OvaExtractResult:
    """
    Validated metadata and extracted primary disk path from an OVA archive.
    """

    name: str
    vcpus: int
    memory_mib: int
    disk_filename: str
    disk_path: Path
    disk_sha256: str
    disk_bytes: int


def parse_ova_archive(ova_path: Path, extract_dir: Path) -> OvaExtractResult:
    """
    Safely validate an OVA archive, parse its OVF descriptor/manifest and extract its primary disk.

    Rejects path traversal, symlinks/special tar members, oversized XML, XML DTDs and checksum mismatches.

    :param ova_path: path to uploaded ``.ova`` tar file.
    :param extract_dir: private destination directory for the extracted primary disk.
    :raises ValueError: when the OVA archive or OVF descriptor is invalid or unsafe.
    """
    extract_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(ova_path, "r:*") as archive:
        members = _safe_members(archive)
        ovf_member = next((m for m in members if m.name.lower().endswith(".ovf")), None)
        if ovf_member is None or ovf_member.size > MAX_OVF_BYTES:
            raise ValueError("OVA archive must contain an OVF descriptor within size bounds")

        ovf_bytes = _read_member_bytes(archive, ovf_member)
        name, vcpus, memory_mib, disk_filename = _parse_ovf_xml(ovf_bytes)

        manifest_digests = _read_manifest(archive, members)
        disk_member = _find_disk_member(members, disk_filename)
        if disk_member.size <= 0 or disk_member.size > MAX_OVA_BYTES:
            raise ValueError("OVA disk exceeds allowed upload size")

        dest = extract_dir / "source"
        digest, written = _extract_member_stream(archive, disk_member, dest)

    _verify_manifest(manifest_digests, disk_member.name, digest)
    return OvaExtractResult(
        name=name,
        vcpus=vcpus,
        memory_mib=memory_mib,
        disk_filename=disk_member.name,
        disk_path=dest,
        disk_sha256=digest,
        disk_bytes=written,
    )


def _safe_members(archive: tarfile.TarFile) -> list[tarfile.TarInfo]:
    """
    Collect bounded regular-file tar members and forbid traversal or special files.

    :param archive: opened tarfile handle.
    :raises ValueError: on unsafe paths, links or excessive member counts.
    """
    members: list[tarfile.TarInfo] = []
    for member in archive.getmembers():
        if len(members) >= MAX_TAR_MEMBERS:
            raise ValueError("OVA archive contains too many entries")

        parsed = PurePosixPath(member.name)
        unsafe_path = member.name.startswith("/") or ".." in parsed.parts
        unsupported_type = not member.isreg() and not member.isdir()
        if unsafe_path or unsupported_type:
            raise ValueError(f"unsafe OVA tar member {member.name}")

        if member.isreg():
            members.append(member)

    return members


def _read_member_bytes(archive: tarfile.TarFile, member: tarfile.TarInfo) -> bytes:
    """
    Read one regular tar member completely into memory.

    :param archive: opened tarfile handle.
    :param member: regular file entry.
    :return: One regular tar member completely into memory.
    """
    stream = archive.extractfile(member)
    if stream is None:
        raise ValueError(f"cannot read OVA entry {member.name}")

    with stream:
        return stream.read()


def _parse_ovf_xml(raw: bytes) -> tuple[str, int, int, str]:
    """
    Parse VM name, vCPUs, memory MiB and primary disk filename from an OVF ``Envelope`` XML.

    :param raw: UTF-8 OVF descriptor bytes.
    :raises ValueError: on malformed XML, DTD declarations or missing disk reference.
    """
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise ValueError("OVF XML must not contain DOCTYPE or ENTITY declarations")

    try:
        # DOCTYPE/ENTITY declarations are rejected above; stdlib XMLParser does not resolve external entities.
        root = ET.fromstring(raw)  # noqa: S314
    except ET.ParseError as error:
        raise ValueError("malformed OVF XML") from error

    references = {
        elem.attrib.get("id") or _attr_local(elem, "id"): elem.attrib.get("href") or _attr_local(elem, "href")
        for elem in _iter_local(root, "File")
    }
    first_disk_ref = next((href for href in references.values() if href), None)
    if not first_disk_ref:
        raise ValueError("OVF descriptor contains no referenced disk file")

    vm_name = next((elem.text.strip() for elem in _iter_local(root, "Name") if elem.text and elem.text.strip()), "vm")
    vcpus, memory_mib = _extract_resources(root)
    return vm_name[:64], max(1, min(vcpus, 256)), max(MIN_MEMORY_MIB, min(memory_mib, 1_048_576)), first_disk_ref


def _extract_resources(root: ET.Element) -> tuple[int, int]:
    """
    Extract CPU count (ResourceType=3) and memory MiB (ResourceType=4) from OVF items.

    :param root: parsed OVF root element.
    """
    vcpus = DEFAULT_VCPUS
    memory_mib = DEFAULT_MEMORY_MIB
    for item in _iter_local(root, "Item"):
        rtype = _child_local_text(item, "ResourceType")
        qty_raw = _child_local_text(item, "VirtualQuantity")
        if qty_raw is None or not qty_raw.isdigit():
            continue

        qty = int(qty_raw)
        if rtype == "3":
            vcpus = qty
        elif rtype == "4":
            memory_mib = qty

    return vcpus, memory_mib


def _iter_local(root: ET.Element, tag: str) -> list[ET.Element]:
    """
    Find all elements under ``root`` matching ``tag`` regardless of XML namespace.

    :param root: root XML element.
    :param tag: local element tag name.
    :return: All elements under ``root`` matching ``tag`` regardless of XML namespace.
    """
    return [elem for elem in root.iter() if elem.tag.rsplit("}", 1)[-1] == tag]


def _attr_local(elem: ET.Element, name: str) -> str | None:
    """
    Find an attribute on ``elem`` matching local name ``name`` regardless of namespace.

    :param elem: XML element.
    :param name: local attribute name.
    :return: An attribute on ``elem`` matching local name ``name`` regardless of namespace.
    """
    return next((val for key, val in elem.attrib.items() if key.rsplit("}", 1)[-1] == name), None)


def _child_local_text(elem: ET.Element, tag: str) -> str | None:
    """
    Return stripped text of the first child matching local name ``tag``.

    :param elem: parent XML element.
    :param tag: local tag name.
    :return: Stripped text of the first child matching local name ``tag``.
    """
    for child in elem:
        if child.tag.rsplit("}", 1)[-1] == tag and child.text:
            return child.text.strip()

    return None


def _read_manifest(archive: tarfile.TarFile, members: list[tarfile.TarInfo]) -> dict[str, str]:
    """
    Parse optional ``.mf`` SHA-256 manifest mapping filenames to expected hex digests.

    :param archive: opened tarfile handle.
    :param members: validated tarfile entries.
    """
    mf_member = next((m for m in members if m.name.lower().endswith(".mf") and m.size <= MAX_OVF_BYTES), None)
    if mf_member is None:
        return {}

    text = _read_member_bytes(archive, mf_member).decode("utf-8", errors="strict")

    digests: dict[str, str] = {}
    for line in text.splitlines():
        if line.startswith("SHA256(") and ")=" in line:
            head, hex_digest = line.split(")=", 1)
            digests[head.removeprefix("SHA256(").strip()] = hex_digest.strip().lower()

    return digests


def _find_disk_member(members: list[tarfile.TarInfo], expected: str) -> tarfile.TarInfo:
    """
    Locate the primary disk tar member referenced by the OVF descriptor.

    :param members: validated tarfile entries.
    :param expected: ``href`` filename from OVF ``<References>``.
    :raises ValueError: when the referenced disk member is missing.
    """
    expected_name = PurePosixPath(expected).name
    for member in members:
        if member.name == expected or PurePosixPath(member.name).name == expected_name:
            return member

    raise ValueError(f"disk member {expected} referenced by OVF was not found in OVA")


def _extract_member_stream(archive: tarfile.TarFile, member: tarfile.TarInfo, dest: Path) -> tuple[str, int]:
    """
    Stream one tar member to ``dest`` while computing its SHA-256 and exact byte count.

    :param archive: opened tarfile handle.
    :param member: disk tar member.
    :param dest: local destination file.
    """
    stream = archive.extractfile(member)
    if stream is None:
        raise ValueError(f"cannot extract {member.name}")

    hasher = hashlib.sha256()
    written = 0
    with stream, dest.open("wb") as handle:
        for chunk in iter(lambda: stream.read(MIB), b""):
            handle.write(chunk)
            hasher.update(chunk)
            written += len(chunk)

    return hasher.hexdigest(), written


def _verify_manifest(digests: dict[str, str], filename: str, actual: str) -> None:
    """
    Verify extracted disk SHA-256 matches the ``.mf`` manifest entry if present.

    :param digests: parsed ``.mf`` manifest digests.
    :param filename: extracted tar member name.
    :param actual: computed SHA-256 hex digest.
    :raises ValueError: if the manifest declares a different SHA-256 digest.
    """
    expected = digests.get(filename) or digests.get(PurePosixPath(filename).name)
    if expected is not None and expected != actual:
        raise ValueError(f"OVA manifest checksum mismatch for {filename}")
