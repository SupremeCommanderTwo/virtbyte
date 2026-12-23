"""
Provisioning: volumes and domains from typed models, replayable and fail-closed.
"""

import base64
import hashlib
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.client.testing import AsyncFakeTransport
from libvirtpy.rpc.errors import NoStorageVolumeError
from libvirtpy.xml.capabilities import Capabilities
from libvirtpy.xml.domain import Domain
from libvirtpy.xml.storage import Volume

from virtbyte_agent.integrations.image_cache import ImageCache
from virtbyte_agent.repositories.journal import CommandJournal
from virtbyte_agent.services.commands import CommandExecutor, CommandPolicy, GuestHandlers
from virtbyte_agent.services.provisioner import Provisioner, ProvisioningArtifacts, ProvisioningPolicy
from virtbyte_contracts.commands import (
    CloudInitSpec,
    CommandKind,
    CommandOutcome,
    CommandRequest,
    ImageSource,
    ProvisionSpec,
)
from virtbyte_contracts.storage import IsoSource

NODE, PROJECT = uuid4(), uuid4()
GIB = 1 << 30
MAC = "52:54:00:aa:bb:cc"
KVM = (
    "<capabilities><host><uuid>6f5b1d76-0a7e-4a3c-9d38-1a6a3e9d2a11</uuid>"
    "<cpu><arch>x86_64</arch></cpu></host><guest><os_type>hvm</os_type>"
    "<arch name='x86_64'><wordsize>64</wordsize><domain type='qemu'/>"
    "<domain type='{kvm}'/></arch></guest></capabilities>"
)


class Host(AsyncLibvirtClient):
    """
    The fake daemon, taught the few queries it lacks, recording what it is told.
    """

    pool_uuid: UUID
    network_uuid: UUID

    def __init__(self) -> None:
        super().__init__(AsyncFakeTransport())
        self.pool_active = True
        self.network_active = True
        self.kvm = "kvm"
        self.uploads: list[tuple[str, int, bytes]] = []
        self.cloned: list[tuple[str, str, str, str]] = []
        self.resizes: list[tuple[str, int]] = []
        self.deleted: list[str] = []
        self.refreshed_pools: list[str] = []
        self._delayed_volumes: set[str] = set()
        self._pending: dict[str, int] = {}

    async def is_pool_active(self, pool: object) -> bool:
        return self.pool_active

    async def is_network_active(self, network: object) -> bool:
        return self.network_active

    async def get_capabilities(self) -> Capabilities:
        return Capabilities.from_xml(KVM.format(kvm=self.kvm))

    async def get_pool_volume_path(self, pool: object, volume: object) -> str:
        return f"/pool/{volume}"

    async def upload_pool_volume(  # type: ignore[override]
        self, pool: object, volume: object, offset: int = 0, length: int = 0, *, flags: int = 0
    ) -> Sink:
        return Sink(self, str(volume), length)

    async def create_pool_volume_from(  # type: ignore[override]
        self,
        pool: object,
        volume: object,
        clone_volume: object,
        *,
        source_pool: object | None = None,
        flags: int = 0,
    ) -> object:
        created = await super().create_pool_volume(pool, volume)  # type: ignore[arg-type]
        name = created.name
        self.cloned.append((str(pool), name, str(source_pool or pool), str(clone_volume)))
        return created

    async def resize_pool_volume(  # type: ignore[override]
        self, pool: object, volume: object, capacity: int, *args: object, **kwargs: object
    ) -> None:
        self.resizes.append((str(volume), capacity))

    async def delete_pool_volume(self, pool: object, volume: object, *args: object, **kwargs: object) -> None:
        self.deleted.append(str(volume))
        await super().delete_pool_volume(pool, volume)  # type: ignore[arg-type]

    async def lookup_pool_volume(self, pool: object, name: str) -> object:  # type: ignore[override]
        if name in self._delayed_volumes:
            raise NoStorageVolumeError(f"{name} not visible before refresh")
        return await super().lookup_pool_volume(pool, name)  # type: ignore[arg-type]

    async def refresh_pool(self, pool: object) -> object:  # type: ignore[override]
        self.refreshed_pools.append(str(pool))
        for delayed in list(self._delayed_volumes):
            await self.create_pool_volume(
                pool,  # type: ignore[arg-type]
                f"<volume><name>{delayed}</name><capacity>1073741824</capacity></volume>",
            )
            self._delayed_volumes.remove(delayed)
        return await super().refresh_pool(pool)  # type: ignore[arg-type]


class Sink:
    """
    A stand-in for a libvirt upload stream.
    """

    def __init__(self, host: Host, volume: str, length: int) -> None:
        self.host, self.volume, self.length = host, volume, length
        self.data = b""

    async def write(self, data: bytes) -> int:
        self.data += data
        return len(data)

    async def close(self) -> None:
        self.host.uploads.append((self.volume, self.length, self.data))


@pytest.fixture
async def host() -> Host:
    fake = Host()
    pool = await fake.define_pool("<pool type='dir'><name>images</name><target><path>/pool</path></target></pool>")
    await fake.start_pool(pool)
    network = await fake.define_network("<network><name>lan</name></network>")
    await fake.start_network(network)
    fake.pool_uuid = UUID(str(pool.uuid))
    fake.network_uuid = UUID(str(network.uuid))
    return fake


@pytest.fixture
def journal(tmp_path: Path) -> Iterator[CommandJournal]:
    opened = CommandJournal(tmp_path / "operations")
    yield opened
    opened.close()


async def fake_seed(vm_id: UUID, settings: CloudInitSpec) -> bytes:
    return f"ISO:{vm_id}:{settings.hostname}".encode()


@pytest.fixture
def executor(host: Host, journal: CommandJournal, tmp_path: Path) -> CommandExecutor:
    provisioner = Provisioner(
        host,
        ProvisioningPolicy(frozenset({host.pool_uuid}), frozenset({host.network_uuid})),
        ProvisioningArtifacts(ImageCache(tmp_path / "images"), seed_builder=fake_seed),
    )
    return CommandExecutor(host, journal, CommandPolicy(NODE), GuestHandlers(provisioner=provisioner))


def spec(host: Host, **changes: object) -> ProvisionSpec:
    fields: dict[str, object] = {
        "name": "web-01",
        "vcpus": 2,
        "memory_mib": 1024,
        "disk_gib": 8,
        "storage_pool_uuid": host.pool_uuid,
        "network_uuid": host.network_uuid,
        "mac": MAC,
    }
    return ProvisionSpec(**(fields | changes))


def command(host: Host, vm: UUID | None = None, guest: UUID | None = None, **changes: object) -> CommandRequest:
    return CommandRequest(
        command_id=uuid4(),
        kind=CommandKind.PROVISION,
        node_id=NODE,
        project_id=PROJECT,
        vm_id=vm or uuid4(),
        libvirt_uuid=guest or uuid4(),
        generation=1,
        deadline_unix_ms=int((time.time() + 300) * 1000),
        provision=spec(host, **changes),
    )


async def cached(executor: CommandExecutor, data: bytes) -> ImageSource:
    assert executor.provisioner is not None
    digest = hashlib.sha256(data).hexdigest()

    async def body() -> AsyncIterator[bytes]:
        yield data

    await executor.provisioner.cache.store(digest, len(data), body())
    return ImageSource(sha256=digest, file_bytes=len(data), virtual_bytes=GIB)


async def test_a_blank_vm_is_defined_stopped_from_typed_models(host: Host, executor: CommandExecutor) -> None:
    request = command(host)

    response = await executor.execute(request)

    domain = await host.lookup_domain(request.libvirt_uuid)
    assert (response.outcome, response.stage) == (CommandOutcome.SUCCEEDED, "defined")
    assert response.observed_state is not None and response.observed_state.value == "stopped"
    assert (domain.name, domain.vcpu.value) == ("web-01", 2)  # type: ignore[union-attr]
    assert domain.type == "kvm"
    assert domain.devices.interfaces[0].mac.address == MAC  # type: ignore[union-attr]
    volumes = await host.list_pool_volumes(host.pool_uuid)
    assert [v.name for v in volumes] == [f"virtbyte-{request.vm_id}-root.qcow2"]
    assert host.uploads == []


async def test_replays_and_a_new_command_for_the_same_vm_create_nothing_twice(
    host: Host, executor: CommandExecutor
) -> None:
    request = command(host)
    first = await executor.execute(request)

    replay = await executor.execute(request)
    again = await executor.execute(
        command(host, vm=request.vm_id, guest=request.libvirt_uuid).model_copy(
            update={"generation": 2, "provision": request.provision}
        )
    )

    assert replay == first
    assert (again.outcome, again.stage) == (CommandOutcome.SUCCEEDED, "already-defined")
    assert len(await host.list_domains()) == 1


async def test_an_image_is_uploaded_whole_and_the_volume_grown_to_the_disk(
    host: Host, executor: CommandExecutor
) -> None:
    source = await cached(executor, b"qcow2-bytes")
    request = command(host, image=source)

    response = await executor.execute(request)

    name = f"virtbyte-{request.vm_id}-root.qcow2"
    assert response.outcome is CommandOutcome.SUCCEEDED
    assert host.uploads == [(name, len(b"qcow2-bytes"), b"qcow2-bytes")]
    assert host.resizes == [(name, 8 * GIB)]


async def test_an_image_that_is_not_cached_is_retryable_and_changes_nothing(
    host: Host, executor: CommandExecutor
) -> None:
    missing = ImageSource(sha256="0" * 64, file_bytes=10, virtual_bytes=GIB)

    response = await executor.execute(command(host, image=missing))

    assert (response.outcome, response.stage) == (CommandOutcome.RETRYABLE, "image-missing")
    assert await host.list_domains() == []
    assert await host.list_pool_volumes(host.pool_uuid) == []


async def test_a_tampered_cache_entry_is_never_used(host: Host, executor: CommandExecutor) -> None:
    source = await cached(executor, b"good bytes")
    assert executor.provisioner is not None
    executor.provisioner.cache.path(source.sha256).write_bytes(b"bad  bytes")

    response = await executor.execute(command(host, image=source))

    assert response.stage == "image-missing"
    assert not executor.provisioner.cache.path(source.sha256).exists()


async def test_a_partial_volume_from_an_earlier_attempt_is_replaced_before_the_domain(
    host: Host, executor: CommandExecutor
) -> None:
    source = await cached(executor, b"image")
    request = command(host, image=source)
    await host.create_pool_volume(
        host.pool_uuid,
        f"<volume><name>virtbyte-{request.vm_id}-root.qcow2</name><capacity>1024</capacity></volume>",
    )

    response = await executor.execute(request)

    assert response.outcome is CommandOutcome.SUCCEEDED
    assert host.deleted == [f"virtbyte-{request.vm_id}-root.qcow2"]
    assert len(host.uploads) == 1


@pytest.mark.parametrize("which", ["storage_pool_uuid", "network_uuid"])
async def test_an_unapproved_pool_or_network_is_refused_before_any_effect(
    host: Host, executor: CommandExecutor, which: str
) -> None:
    response = await executor.execute(command(host, **{which: uuid4()}))

    assert (response.outcome, response.stage) == (CommandOutcome.FAILED, "not-approved")
    assert await host.list_domains() == []


@pytest.mark.parametrize("inactive", ["pool_active", "network_active"])
async def test_an_inactive_pool_or_network_is_refused(host: Host, executor: CommandExecutor, inactive: str) -> None:
    setattr(host, inactive, False)

    response = await executor.execute(command(host))

    assert (response.outcome, response.stage) == (CommandOutcome.FAILED, "inactive")


async def test_kvm_is_required_unless_the_operator_says_otherwise(
    host: Host, journal: CommandJournal, tmp_path: Path
) -> None:
    host.kvm = "xen"
    pools, networks = frozenset({host.pool_uuid}), frozenset({host.network_uuid})
    strict = CommandExecutor(
        host,
        journal,
        CommandPolicy(NODE),
        GuestHandlers(
            provisioner=Provisioner(
                host, ProvisioningPolicy(pools, networks), ProvisioningArtifacts(ImageCache(tmp_path / "a"))
            )
        ),
    )
    lenient = CommandExecutor(
        host,
        journal,
        CommandPolicy(NODE),
        GuestHandlers(
            provisioner=Provisioner(
                host,
                ProvisioningPolicy(pools, networks, require_kvm=False),
                ProvisioningArtifacts(ImageCache(tmp_path / "b")),
            )
        ),
    )

    refused = await strict.execute(command(host))
    request = command(host)
    allowed = await lenient.execute(request)

    assert refused.stage == "no-kvm"
    assert allowed.outcome is CommandOutcome.SUCCEEDED
    assert (await host.lookup_domain(request.libvirt_uuid)).type == "qemu"


async def test_a_domain_with_the_same_uuid_but_other_settings_is_never_touched(
    host: Host, executor: CommandExecutor
) -> None:
    guest = uuid4()
    await host.define_domain(
        Domain.from_xml(
            f"<domain type='kvm'><name>someone-else</name><uuid>{guest}</uuid>"
            "<memory unit='MiB'>512</memory><vcpu>1</vcpu>"
            "<os><type>hvm</type></os></domain>"
        )
    )

    response = await executor.execute(command(host, guest=guest))

    assert (response.outcome, response.stage) == (CommandOutcome.FAILED, "mismatch")
    assert (await host.lookup_domain(guest)).name == "someone-else"


async def test_provisioning_is_refused_when_the_agent_did_not_opt_in(host: Host, journal: CommandJournal) -> None:
    plain = CommandExecutor(host, journal, CommandPolicy(NODE))

    response = await plain.execute(command(host))

    assert response.outcome is CommandOutcome.FAILED
    assert "not enabled" in (response.message or "")


def test_a_spec_cannot_carry_paths_or_oversized_values(host: Host) -> None:
    for bad in ({"name": "../etc"}, {"name": ""}, {"vcpus": 0}, {"disk_gib": 2000}, {"mac": "00:11:22:33:44:55"}):
        with pytest.raises(ValueError):
            spec(host, **bad)
    with pytest.raises(ValueError):
        spec(host, disk_gib=1, image=ImageSource(sha256="a" * 64, file_bytes=1, virtual_bytes=2 * GIB))


KEY = "ssh-ed25519 " + base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes(32)).decode()
SETTINGS = CloudInitSpec(hostname="guest", username="ops", ssh_authorized_keys=[KEY])


async def test_data_disks_and_the_seed_cdrom_are_created_and_attached(host: Host, executor: CommandExecutor) -> None:
    source = await cached(executor, b"image")
    request = command(host, image=source, cloud_init=SETTINGS, data_disks=[{"size_gib": 5}, {"size_gib": 6}])

    response = await executor.execute(request)

    domain = await host.lookup_domain(request.libvirt_uuid)
    disks = {d.target.dev: d for d in domain.devices.disks}  # type: ignore[union-attr]
    assert response.outcome is CommandOutcome.SUCCEEDED
    assert set(disks) == {"vda", "vdb", "vdc", "sdy", "sdz"}
    assert disks["sdy"].device == "cdrom" and disks["sdy"].source is None
    assert disks["sdz"].device == "cdrom" and disks["sdz"].readonly is not None
    assert disks["vdb"].target.bus == "virtio"  # type: ignore[union-attr]
    names = sorted(v.name for v in await host.list_pool_volumes(host.pool_uuid))
    prefix = f"virtbyte-{request.vm_id}"
    assert names == [f"{prefix}-data1.qcow2", f"{prefix}-data2.qcow2", f"{prefix}-root.qcow2", f"{prefix}-seed.iso"]
    assert host.uploads[-1][2] == f"ISO:{request.vm_id}:guest".encode()


async def test_a_replay_confirms_the_same_disk_layout_and_refuses_another(
    host: Host, executor: CommandExecutor
) -> None:
    source = await cached(executor, b"image")
    request = command(host, image=source, cloud_init=SETTINGS, data_disks=[{"size_gib": 5}])
    await executor.execute(request)

    same = await executor.execute(request.model_copy(update={"command_id": uuid4(), "generation": 2}))
    other = request.model_copy(
        update={"command_id": uuid4(), "generation": 3, "provision": spec(host, image=source, data_disks=[])}
    )

    assert same.stage == "already-defined"
    assert (await executor.execute(other)).stage == "mismatch"


async def test_a_partial_seed_volume_is_replaced_before_the_domain(host: Host, executor: CommandExecutor) -> None:
    source = await cached(executor, b"image")
    request = command(host, image=source, cloud_init=SETTINGS)
    await host.create_pool_volume(
        host.pool_uuid,
        f"<volume><name>virtbyte-{request.vm_id}-seed.iso</name><capacity>1024</capacity></volume>",
    )

    response = await executor.execute(request)

    assert response.outcome is CommandOutcome.SUCCEEDED
    assert f"virtbyte-{request.vm_id}-seed.iso" in host.deleted


async def test_an_agent_without_a_seed_builder_refuses_cloud_init_quietly(
    host: Host, journal: CommandJournal, tmp_path: Path
) -> None:
    plain = CommandExecutor(
        host,
        journal,
        CommandPolicy(NODE),
        GuestHandlers(
            provisioner=Provisioner(
                host,
                ProvisioningPolicy(frozenset({host.pool_uuid}), frozenset({host.network_uuid})),
                ProvisioningArtifacts(ImageCache(tmp_path / "x")),
            )
        ),
    )
    source = await cached(plain, b"image")

    response = await plain.execute(command(host, image=source, cloud_init=SETTINGS))

    assert response.stage == "no-cloud-init"
    assert "vm-cloud-init-v1" not in plain.capabilities
    assert await host.list_domains() == []


def test_cloud_init_needs_an_image_and_data_disks_are_bounded(host: Host) -> None:
    with pytest.raises(ValueError, match="image"):
        spec(host, cloud_init=SETTINGS)
    with pytest.raises(ValueError):
        spec(host, data_disks=[{"size_gib": 1}] * 8)
    with pytest.raises(ValueError):
        spec(host, data_disks=[{"size_gib": 0}])


async def test_provisioner_clones_pool_image_and_attaches_pool_iso_directly(
    host: Host, executor: CommandExecutor
) -> None:
    pool_uuid: UUID = host.pool_uuid
    await host.create_pool_volume(
        pool_uuid,
        "<volume><name>ubuntu-base.qcow2</name><capacity>1073741824</capacity></volume>",
    )
    await host.create_pool_volume(
        pool_uuid,
        "<volume><name>ubuntu-live.iso</name><capacity>52428800</capacity></volume>",
    )
    pool_image = ImageSource(
        sha256="a" * 64,
        file_bytes=4096,
        virtual_bytes=GIB,
        pool_uuid=pool_uuid,
        volume_name="ubuntu-base.qcow2",
    )
    pool_iso = IsoSource(
        iso_id=uuid4(),
        sha256="b" * 64,
        file_bytes=52_428_800,
        pool_uuid=pool_uuid,
        volume_name="ubuntu-live.iso",
    )
    request = command(host, image=pool_image, iso=pool_iso)

    response = await executor.execute(request)

    assert response.outcome is CommandOutcome.SUCCEEDED
    assert host.uploads == []
    assert len(host.cloned) == 1
    assert host.cloned[0][2:] == (str(pool_uuid), "ubuntu-base.qcow2")
    domain = await host.lookup_domain(request.libvirt_uuid)
    assert domain.devices is not None
    cdroms = [d for d in domain.devices.disks if d.device == "cdrom"]
    assert len(cdroms) == 1 and getattr(cdroms[0].source, "file", None) == "/pool/ubuntu-live.iso"


async def test_provisioner_auto_refreshes_shared_pool_on_volume_miss(host: Host, executor: CommandExecutor) -> None:
    pool_uuid: UUID = host.pool_uuid
    host._delayed_volumes.add("nfs-shared-ubuntu.qcow2")
    pool_image = ImageSource(
        sha256="a" * 64,
        file_bytes=4096,
        virtual_bytes=GIB,
        pool_uuid=pool_uuid,
        volume_name="nfs-shared-ubuntu.qcow2",
    )
    request = command(host, image=pool_image)

    response = await executor.execute(request)

    assert response.outcome is CommandOutcome.SUCCEEDED
    assert len(host.refreshed_pools) == 1
    assert host.cloned[0][2:] == (str(pool_uuid), "nfs-shared-ubuntu.qcow2")


async def test_provisioner_linked_clone_creates_cow_overlay_and_falls_back_for_raw(
    host: Host, executor: CommandExecutor
) -> None:
    pool_uuid: UUID = host.pool_uuid
    await host.create_pool_volume(
        pool_uuid,
        "<volume><name>ubuntu-qcow2.img</name><capacity>1073741824</capacity>"
        "<target><format type='qcow2'/></target></volume>",
    )
    await host.create_pool_volume(
        pool_uuid,
        "<volume><name>ubuntu-raw.img</name><capacity>1073741824</capacity>"
        "<target><format type='raw'/></target></volume>",
    )

    qcow_req = command(
        host,
        disk_gib=20,
        linked_clone=True,
        image=ImageSource(
            sha256="a" * 64,
            file_bytes=4096,
            virtual_bytes=GIB,
            pool_uuid=pool_uuid,
            volume_name="ubuntu-qcow2.img",
        ),
    )
    linked_res = await executor.execute(qcow_req)
    assert linked_res.outcome is CommandOutcome.SUCCEEDED
    assert host.cloned == []

    overlay_vol = await host.lookup_pool_volume(pool_uuid, f"virtbyte-{qcow_req.vm_id}-root.qcow2")
    assert isinstance(overlay_vol, Volume)
    assert overlay_vol.backing_store is not None
    assert overlay_vol.backing_store.path == "/pool/ubuntu-qcow2.img"
    assert overlay_vol.capacity is not None and overlay_vol.capacity.value == 20 * GIB

    raw_req = command(
        host,
        linked_clone=True,
        image=ImageSource(
            sha256="b" * 64,
            file_bytes=4096,
            virtual_bytes=GIB,
            pool_uuid=pool_uuid,
            volume_name="ubuntu-raw.img",
        ),
    )
    fallback_res = await executor.execute(raw_req)
    assert fallback_res.outcome is CommandOutcome.SUCCEEDED
    assert len(host.cloned) == 1
    assert host.cloned[0][2:] == (str(pool_uuid), "ubuntu-raw.img")
