"""
Private host backup directory for exporting and restoring VM volumes with SHA-256 verification.
"""

import asyncio
import json
from pathlib import Path
from typing import Final
from uuid import UUID

from libvirtpy.client import AsyncLibvirtClient

from virtbyte_agent.integrations.streaming import read_chunks
from virtbyte_contracts import VirtbyteError
from virtbyte_contracts.commands import BackupDiskSpec
from virtbyte_contracts.file_digest import copy_hashed_stream, sha256_file

__all__ = ["BackupError", "BackupExport", "BackupStore"]

CHUNK_BYTES: Final[int] = 1 << 20


class BackupError(VirtbyteError):
    """
    Reading, verifying or cleaning up a backup artifact failed permanently.
    """


class BackupExport:
    """
    Size and SHA-256 summary of one completed backup export.
    """

    def __init__(self, total_bytes: int, checksums: dict[str, str]) -> None:
        """
        Store export metrics.

        :param total_bytes: cumulative byte count across all exported disks.
        :param checksums: mapping of volume name to lowercase SHA-256 hex digest.
        """
        self.total_bytes = total_bytes
        self.checksums = checksums


class BackupStore:
    """
    Stores per-backup exported disk images and JSON manifests inside a private root directory.
    """

    def __init__(self, root: Path) -> None:
        """
        Create the store under ``root``.

        :param root: base directory exclusively holding agent backup directories.
        """
        self._root = root.resolve()

    def directory_for(self, backup_id: UUID) -> Path:
        """
        Resolve and validate the private directory for ``backup_id``.

        :param backup_id: backup identifier.
        :raises BackupError: if path resolution escapes the configured backup root.
        """
        target = (self._root / str(backup_id)).resolve()
        if not target.is_relative_to(self._root) or target == self._root:
            raise BackupError("backup path escapes configured backup store root")
        return target

    async def export_disks(
        self, client: AsyncLibvirtClient, backup_id: UUID, disks: list[BackupDiskSpec]
    ) -> BackupExport:
        """
        Download each VM disk from libvirt into ``<backup_root>/<backup_id>/`` atomically.

        :param client: connected libvirt client.
        :param backup_id: target backup UUID.
        :param disks: validated VM disk descriptors to export.
        """
        target_dir = self.directory_for(backup_id)
        await asyncio.to_thread(target_dir.mkdir, parents=True, exist_ok=True)
        checksums: dict[str, str] = {}
        total_bytes = 0

        for disk in disks:
            part_path = target_dir / f"{disk.volume_name}.part"
            final_path = target_dir / disk.volume_name
            if await asyncio.to_thread(final_path.exists):
                digest, size = await asyncio.to_thread(sha256_file, final_path)
            else:
                digest, size = await _download_to_file(client, disk, part_path, final_path)
            checksums[disk.volume_name] = digest
            total_bytes += size

        await asyncio.to_thread(_write_manifest, target_dir, backup_id, total_bytes, checksums)
        return BackupExport(total_bytes=total_bytes, checksums=checksums)

    async def restore_disks(
        self,
        client: AsyncLibvirtClient,
        backup_id: UUID,
        disks: list[BackupDiskSpec],
        *,
        verify_checksums: bool,
    ) -> None:
        """
        Verify archived disk checksums and stream them back into target libvirt volumes.

        :param client: connected libvirt client.
        :param backup_id: source backup UUID.
        :param disks: target volumes and expected digests.
        :param verify_checksums: whether to enforce expected SHA-256 verification before upload.
        :raises BackupError: if artifacts are missing or checksum verification fails.
        """
        target_dir = self.directory_for(backup_id)
        if not await asyncio.to_thread(target_dir.is_dir):
            raise BackupError(f"backup archive {backup_id} is missing on this host")

        for disk in disks:
            archive_file = target_dir / disk.volume_name
            if not await asyncio.to_thread(archive_file.is_file):
                raise BackupError(f"backup file {disk.volume_name} is missing")

            digest, size = await asyncio.to_thread(sha256_file, archive_file)
            if verify_checksums and disk.sha256 is not None and digest != disk.sha256:
                raise BackupError(f"checksum mismatch restoring {disk.volume_name}")
            await _upload_from_file(client, disk, archive_file, size)

    def delete_backup(self, backup_id: UUID) -> None:
        """
        Remove all exported files and manifest for ``backup_id``.

        :param backup_id: backup identifier to purge.
        """
        target_dir = self.directory_for(backup_id)
        if not target_dir.exists():
            return
        for entry in sorted(target_dir.iterdir()):
            if entry.is_file():
                entry.unlink()
        target_dir.rmdir()


def _write_manifest(target_dir: Path, backup_id: UUID, total_bytes: int, checksums: dict[str, str]) -> None:
    """
    Atomically write the backup ``manifest.json`` file.

    :param target_dir: backup directory.
    :param backup_id: backup UUID.
    :param total_bytes: cumulative byte count.
    :param checksums: SHA-256 checksum map by volume name.
    """
    manifest = {"backup_id": str(backup_id), "total_bytes": total_bytes, "checksums": checksums}
    manifest_tmp = target_dir / "manifest.json.tmp"
    manifest_tmp.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    manifest_tmp.replace(target_dir / "manifest.json")


async def _download_to_file(
    client: AsyncLibvirtClient,
    disk: BackupDiskSpec,
    part_path: Path,
    final_path: Path,
) -> tuple[str, int]:
    """
    Stream one libvirt storage volume into ``part_path`` and atomically move to ``final_path``.

    :param client: connected libvirt client.
    :param disk: volume descriptor.
    :param part_path: temporary download target.
    :param final_path: destination archive file.
    """
    stream = await client.download_pool_volume(disk.storage_pool_uuid, disk.volume_name)
    try:
        with part_path.open("wb") as handle:
            digest, size = await copy_hashed_stream(read_chunks(stream.read, CHUNK_BYTES), handle)
    finally:
        await stream.close()

    await asyncio.to_thread(part_path.replace, final_path)
    return digest, size


async def _upload_from_file(
    client: AsyncLibvirtClient,
    disk: BackupDiskSpec,
    archive_file: Path,
    size: int,
) -> None:
    """
    Stream a verified archive file back into a libvirt pool volume.

    :param client: connected libvirt client.
    :param disk: target pool/volume descriptor.
    :param archive_file: verified backup file.
    :param size: exact byte length of ``archive_file``.
    """
    stream = await client.upload_pool_volume(disk.storage_pool_uuid, disk.volume_name, 0, size)
    try:
        with archive_file.open("rb") as handle:
            for chunk in iter(lambda: handle.read(CHUNK_BYTES), b""):
                await stream.write(chunk)
    finally:
        await stream.close()
