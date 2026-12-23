#!/usr/bin/env python3
"""
Isolated cloud-init NoCloud lab against a real unprivileged ``libvirtd`` session.

Exercises ``build_seed`` (``xorriso``), Netplan v2 static network config, deterministic ISO
bytes on replay, ``Provisioner`` domain definition, and seed/volume cleanup.
"""

import asyncio
import hashlib
import shutil
import tempfile
import time
from collections.abc import AsyncIterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from libvirt_lab import create_resources, lab_session
from libvirtpy.client import AsyncLibvirtClient

from virtbyte_agent.collectors.hypervisor import kvm_supported
from virtbyte_agent.integrations.cloudinit import build_seed, find_xorriso
from virtbyte_agent.integrations.image_cache import ImageCache
from virtbyte_agent.repositories.journal import CommandJournal
from virtbyte_agent.services.provisioner import Provisioner, ProvisioningArtifacts, ProvisioningPolicy
from virtbyte_contracts.commands import (
    CloudInitNetworkSpec,
    CloudInitSpec,
    CommandKind,
    CommandOutcome,
    CommandRequest,
    ImageSource,
    ProvisionSpec,
)

__all__ = ["main", "run_lab"]


@dataclass(frozen=True, slots=True)
class SeedFixture:
    """
    Guest identity, cloud-init settings and expected deterministic seed bytes.
    """

    vm_id: UUID
    cloud_init: CloudInitSpec
    expected_bytes: bytes


@dataclass(frozen=True, slots=True)
class ProvisionLab:
    """
    Private workspace, verified image cache and seed builder for the replay check.
    """

    root: Path
    cache: ImageCache
    xorriso: Path


async def run_lab() -> None:
    """
    Run the end-to-end cloud-init seed + real ``libvirtd`` provisioning probe.
    """
    libvirtd = shutil.which("libvirtd")
    xorriso = find_xorriso()
    if libvirtd is None or xorriso is None:
        raise SystemExit("cloud-init lab requires both libvirtd and xorriso")

    ci_spec = _cloud_init_spec()
    vm_id = uuid4()
    seed_bytes = await build_seed(xorriso, vm_id, ci_spec)
    if seed_bytes != await build_seed(xorriso, vm_id, ci_spec):
        raise RuntimeError("cloud-init seed ISO is not deterministic")

    with tempfile.TemporaryDirectory(prefix="vb-ci-", dir="/tmp") as tmp:
        await _provision_lab(Path(tmp), libvirtd, xorriso, SeedFixture(vm_id, ci_spec, seed_bytes))

    digest = hashlib.sha256(seed_bytes).hexdigest()[:16]
    print(f"PASS: cloud-init lab verified (seed_bytes={len(seed_bytes)}, sha256={digest}...)")


def main() -> None:
    """
    Entry point for the cloud-init integration lab.
    """
    asyncio.run(run_lab())


async def _prepare_tiny_image(cache: ImageCache, work_dir: Path) -> ImageSource:
    """
    Create a tiny valid ``qcow2`` image, store it in ``cache``, and return its ``ImageSource``.

    :param cache: agent image cache.
    :param work_dir: temporary directory for building the sample qcow2 file.
    """
    sample = work_dir / "sample.qcow2"
    qemu_img = shutil.which("qemu-img")
    if qemu_img is None:
        raise SystemExit("cloud-init lab requires qemu-img")

    proc = await asyncio.create_subprocess_exec(
        qemu_img,
        "create",
        "-f",
        "qcow2",
        str(sample),
        "1G",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    if await proc.wait() != 0:
        raise RuntimeError("qemu-img create failed")

    raw = await asyncio.to_thread(sample.read_bytes)
    digest = hashlib.sha256(raw).hexdigest()

    async def chunks() -> AsyncIterator[bytes]:
        """
        Yield the next item from the active stream.

        :yields: The next byte chunk of the stream.
        """
        yield raw

    await cache.store(digest, len(raw), chunks())
    return ImageSource(sha256=digest, file_bytes=len(raw), virtual_bytes=1 << 30)


def _cloud_init_spec() -> CloudInitSpec:
    """
    Prepare the lab's SSH public key and static guest network settings.
    """
    pub_key = (
        ed25519.Ed25519PrivateKey.generate()
        .public_key()
        .public_bytes(serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH)
        .decode("ascii")
    )
    return CloudInitSpec(
        hostname="ci-lab-01",
        username="virt",
        ssh_authorized_keys=[pub_key],
        network=CloudInitNetworkSpec(
            dhcp4=False,
            addresses=["10.42.0.10/24"],
            gateway4="10.42.0.1",
            nameservers=["1.1.1.1"],
        ),
    )


async def _provision_lab(root: Path, libvirtd: str, xorriso: Path, fixture: SeedFixture) -> None:
    """
    Verify provisioning replay and seed contents in an isolated libvirt session.

    :param root: lab workspace.
    :param libvirtd: daemon executable.
    :param xorriso: ISO builder executable.
    :param fixture: guest cloud-init input and expected seed media.
    """
    pool_dir = root / "pool"
    cache = ImageCache(root / "imgs")
    image_source = await _prepare_tiny_image(cache, root)
    async with lab_session(root, libvirtd, 60) as client:
        pool, net = await create_resources(client, pool_dir, "ci-pool", "ci-br")
        request = _lab_request(fixture, image_source, UUID(str(pool.uuid)), UUID(str(net.uuid)))
        await _replay_provision(client, ProvisionLab(root, cache, xorriso), request)

        seed_file = pool_dir / f"virtbyte-{fixture.vm_id}-seed.iso"
        seed_on_disk = await asyncio.to_thread(seed_file.read_bytes)
        if not seed_on_disk.startswith(fixture.expected_bytes):
            raise RuntimeError("seed ISO on pool differs from deterministic build_seed output")


def _lab_request(fixture: SeedFixture, image_source: ImageSource, pool_id: UUID, network_id: UUID) -> CommandRequest:
    """
    Build the immutable command used for both provision attempts.

    :param fixture: target guest cloud-init settings.
    :param image_source: verified root disk image.
    :param pool_id: approved storage pool UUID.
    :param network_id: approved network UUID.
    :return: The immutable command used for both provision attempts.
    """
    return CommandRequest(
        command_id=uuid4(),
        kind=CommandKind.PROVISION,
        node_id=uuid4(),
        project_id=uuid4(),
        vm_id=fixture.vm_id,
        libvirt_uuid=uuid4(),
        generation=1,
        deadline_unix_ms=int((time.time() + 120) * 1000),
        provision=ProvisionSpec(
            name="ci-lab-01",
            vcpus=1,
            memory_mib=256,
            disk_gib=1,
            storage_pool_uuid=pool_id,
            network_uuid=network_id,
            mac="52:54:00:11:22:33",
            image=image_source,
            cloud_init=fixture.cloud_init,
        ),
    )


async def _replay_provision(client: AsyncLibvirtClient, lab: ProvisionLab, request: CommandRequest) -> None:
    """
    Provision twice against the same journal and check both responses.

    :param client: live libvirt client.
    :param lab: private workspace and artifact dependencies.
    :param request: immutable provision command.
    """
    provision = request.provision
    if provision is None:
        raise ValueError("lab command is missing provisioning settings")

    async def make_seed(target_vm_id: UUID, target_spec: CloudInitSpec) -> bytes:
        """
        Build NoCloud seed media for ``target_vm_id`` using ``xorriso``.

        :param target_vm_id: target VM UUID.
        :param target_spec: validated cloud-init settings.
        :return: NoCloud seed media for ``target_vm_id`` using ``xorriso``.
        """
        return await build_seed(lab.xorriso, target_vm_id, target_spec)

    require_kvm = await kvm_supported(client)
    with closing(CommandJournal(lab.root / "ops")) as journal:
        provisioner = Provisioner(
            client,
            ProvisioningPolicy(
                frozenset({provision.storage_pool_uuid}), frozenset({provision.network_uuid}), require_kvm=require_kvm
            ),
            ProvisioningArtifacts(lab.cache, seed_builder=make_seed),
            journal=journal,
        )

        journal.begin(request)
        first = await provisioner.provision(request)
        replay = await provisioner.provision(request)

    if first.outcome is not CommandOutcome.SUCCEEDED or replay.outcome is not CommandOutcome.SUCCEEDED:
        raise RuntimeError(f"provision failed: first={first.message}, replay={replay.message}")


if __name__ == "__main__":
    main()
