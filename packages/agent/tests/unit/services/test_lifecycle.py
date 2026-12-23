"""
Force-stop, configuration, deletion and cleanup of platform-made VMs.
"""

import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from libvirtpy.xml.domain import Domain
from libvirtpy.xml.domain.devices import Devices
from provision_support import Hypervisor

from virtbyte_agent.integrations.image_cache import ImageCache
from virtbyte_agent.repositories.journal import CommandJournal
from virtbyte_agent.services.commands import CommandExecutor, CommandPolicy, GuestHandlers
from virtbyte_agent.services.lifecycle import Lifecycle, LifecyclePermissions, LifecyclePolicy
from virtbyte_agent.services.provisioner import Provisioner, ProvisioningArtifacts, ProvisioningPolicy
from virtbyte_contracts.commands import (
    CleanupSpec,
    CommandKind,
    CommandOutcome,
    CommandRequest,
    CommandResponse,
    ConfigureSpec,
    DataDiskSpec,
    DeletePolicy,
    DeleteSpec,
    HardwareProfile,
    ProvisionSpec,
    SnapshotSpec,
)
from virtbyte_contracts.storage import IsoSource

NODE, PROJECT = uuid4(), uuid4()
MAC = "52:54:00:aa:bb:cc"


class Site:
    """
    One agent over a fake host, with every opt-in switchable.
    """

    def __init__(self, tmp_path: Path, **flags: bool) -> None:
        self.host = Hypervisor()
        self.journal = CommandJournal(tmp_path / "operations")
        self.flags = flags
        self.pool = UUID(int=0)
        self.network = UUID(int=0)
        self.tmp = tmp_path
        self._executor: CommandExecutor | None = None
        self.generation = 0

    async def start(self) -> None:
        pool = await self.host.define_pool(
            "<pool type='dir'><name>images</name><target><path>/pool</path></target></pool>"
        )
        network = await self.host.define_network("<network><name>lan</name></network>")
        await self.host.start_pool(pool)
        await self.host.start_network(network)
        self.pool, self.network = UUID(str(pool.uuid)), UUID(str(network.uuid))
        pools = frozenset({self.pool})
        provisioner = Provisioner(
            self.host,
            ProvisioningPolicy(pools, frozenset({self.network})),
            ProvisioningArtifacts(ImageCache(self.tmp / "images")),
        )
        self._executor = CommandExecutor(
            self.host,
            self.journal,
            CommandPolicy(NODE, allow_force_stop=self.flags.get("force_stop", True)),
            GuestHandlers(
                provisioner=provisioner,
                lifecycle=Lifecycle(
                    self.host,
                    LifecyclePolicy(
                        pools,
                        LifecyclePermissions(
                            allow_delete=self.flags.get("delete", True),
                            allow_cleanup=self.flags.get("cleanup", True),
                            allow_snapshots=self.flags.get("snapshots", True),
                            allow_online_ops=self.flags.get("online_ops", False),
                        ),
                    ),
                ),
            ),
        )

    @property
    def executor(self) -> CommandExecutor:
        assert self._executor is not None
        return self._executor

    def command(self, kind: CommandKind, vm: UUID, guest: UUID, **specs: object) -> CommandRequest:
        self.generation += 1
        return CommandRequest(
            command_id=uuid4(),
            kind=kind,
            node_id=NODE,
            project_id=PROJECT,
            vm_id=vm,
            libvirt_uuid=guest,
            generation=self.generation,
            deadline_unix_ms=int((time.time() + 300) * 1000),
            **specs,
        )

    async def run(self, request: CommandRequest) -> CommandResponse:
        return await self.executor.execute(request)

    async def provisioned(self, **changes: object) -> tuple[UUID, UUID]:
        vm, guest = uuid4(), uuid4()
        spec = ProvisionSpec(
            name="web-01",
            vcpus=2,
            memory_mib=1024,
            disk_gib=8,
            storage_pool_uuid=self.pool,
            network_uuid=self.network,
            mac=MAC,
            data_disks=[DataDiskSpec(size_gib=2)],
            **changes,
        )
        response = await self.run(self.command(CommandKind.PROVISION, vm, guest, provision=spec))
        assert response.outcome is CommandOutcome.SUCCEEDED
        return vm, guest

    def configure_spec(self, **changes: object) -> ConfigureSpec:
        fields: dict[str, object] = {
            "vcpus": 4,
            "memory_mib": 2048,
            "hardware": HardwareProfile(),
            "storage_pool_uuid": self.pool,
            "data_disk_count": 1,
            "has_seed": False,
        }
        return ConfigureSpec(**(fields | changes))

    def delete_spec(self, policy: DeletePolicy, **changes: object) -> DeleteSpec:
        fields: dict[str, object] = {
            "policy": policy,
            "storage_pool_uuid": self.pool,
            "data_disk_count": 1,
            "has_seed": False,
        }
        return DeleteSpec(**(fields | changes))

    async def volumes(self) -> list[str]:
        return sorted(v.name for v in await self.host.list_pool_volumes(self.pool))


@pytest.fixture
async def site(tmp_path: Path) -> AsyncIterator[Site]:
    built = Site(tmp_path)
    await built.start()
    yield built
    built.journal.close()


def parts(domain: Domain) -> tuple[Devices, dict[str, Any]]:
    assert domain.devices is not None
    return domain.devices, {d.target.dev: d for d in domain.devices.disks if d.target}


async def test_force_stop_cuts_power_and_is_idempotent(site: Site) -> None:
    vm, guest = await site.provisioned()
    await site.host.start_domain(guest)

    first = await site.run(site.command(CommandKind.FORCE_STOP, vm, guest))
    again = await site.run(site.command(CommandKind.FORCE_STOP, vm, guest))

    assert (first.outcome, first.stage) == (CommandOutcome.SUCCEEDED, "force-stopped")
    assert first.observed_state is not None and first.observed_state.value == "stopped"
    assert again.stage == "already-stopped"
    assert await site.host.get_domain_state(guest) == 5


async def test_force_stop_is_a_separate_opt_in(tmp_path: Path) -> None:
    site = Site(tmp_path, force_stop=False)
    await site.start()
    vm, guest = await site.provisioned()
    await site.host.start_domain(guest)

    response = await site.run(site.command(CommandKind.FORCE_STOP, vm, guest))

    assert (response.outcome, response.stage) == (CommandOutcome.FAILED, "refused")
    assert await site.host.get_domain_state(guest) == 1
    assert "vm-force-stop-v1" not in site.executor.capabilities
    site.journal.close()


async def test_configure_redefines_the_stopped_vm_with_the_typed_hardware(site: Site) -> None:
    vm, guest = await site.provisioned()
    hardware = HardwareProfile(
        firmware="efi",
        cpu_mode="host-model",
        nic_model="e1000e",
        disk_bus="sata",
        disk_cache="none",
        video="virtio",
        balloon=False,
        rng=True,
    )

    response = await site.run(
        site.command(CommandKind.CONFIGURE, vm, guest, configure=site.configure_spec(hardware=hardware))
    )

    domain = await site.host.lookup_domain(guest)
    devices, disks = parts(domain)
    assert domain.vcpu is not None and domain.os is not None and domain.cpu is not None
    assert (response.outcome, response.stage) == (CommandOutcome.SUCCEEDED, "configured")
    assert (domain.vcpu.value, domain.name, str(domain.uuid)) == (4, "web-01", str(guest))
    assert domain.os.firmware == "efi" and domain.cpu.mode == "host-model"
    # Real libvirt refuses UEFI without ACPI, so every definition carries both.
    assert domain.features is not None and domain.features.acpi is not None
    assert set(disks) == {"sda", "sdb", "sdy"} and disks["sda"].driver.cache == "none"
    assert disks["sdy"].device == "cdrom" and disks["sdy"].source is None
    interface = devices.interfaces[0]
    assert interface.model is not None and interface.mac is not None
    assert (interface.model.type, interface.mac.address) == ("e1000e", MAC)
    assert devices.memballoon is not None and devices.memballoon.model == "none"
    video = devices.videos[0].model
    assert len(devices.rngs) == 1 and video is not None and video.type == "virtio"


async def test_configure_refuses_a_running_guest_a_foreign_disk_and_an_unapproved_pool(site: Site) -> None:
    vm, guest = await site.provisioned()
    await site.host.start_domain(guest)
    running = await site.run(site.command(CommandKind.CONFIGURE, vm, guest, configure=site.configure_spec()))
    await site.host.destroy_domain(guest)
    wrong_layout = await site.run(
        site.command(CommandKind.CONFIGURE, vm, guest, configure=site.configure_spec(data_disk_count=0))
    )
    foreign_pool = await site.run(
        site.command(CommandKind.CONFIGURE, vm, guest, configure=site.configure_spec(storage_pool_uuid=uuid4()))
    )

    assert running.stage == "not-stopped"
    assert wrong_layout.stage == "mismatch"
    assert foreign_pool.stage == "not-approved"
    unchanged = (await site.host.lookup_domain(guest)).vcpu
    assert unchanged is not None and unchanged.value == 2


async def test_delete_with_retain_removes_only_the_definition(site: Site) -> None:
    vm, guest = await site.provisioned()
    before = await site.volumes()

    response = await site.run(site.command(CommandKind.DELETE, vm, guest, delete=site.delete_spec(DeletePolicy.RETAIN)))

    assert (response.outcome, response.stage) == (CommandOutcome.SUCCEEDED, "retained")
    assert await site.host.list_domains() == []
    assert await site.volumes() == before


async def test_delete_owned_removes_every_volume_and_a_replay_still_succeeds(site: Site) -> None:
    vm, guest = await site.provisioned()
    request = site.command(CommandKind.DELETE, vm, guest, delete=site.delete_spec(DeletePolicy.DELETE_OWNED))

    first = await site.run(request)
    replay = await site.run(request)

    assert first.stage == "deleted" and replay == first
    assert await site.volumes() == []
    assert await site.host.list_domains() == []


async def test_a_deleted_vm_accepts_no_further_commands_except_cleanup(site: Site) -> None:
    vm, guest = await site.provisioned()
    await site.run(site.command(CommandKind.DELETE, vm, guest, delete=site.delete_spec(DeletePolicy.RETAIN)))

    start = await site.run(site.command(CommandKind.START, vm, guest))
    cleaned = await site.run(
        site.command(
            CommandKind.CLEANUP,
            vm,
            guest,
            cleanup=CleanupSpec(storage_pool_uuid=site.pool, data_disk_count=1, has_seed=False),
        )
    )

    assert (start.outcome, start.stage) == (CommandOutcome.FAILED, "rejected")
    assert (cleaned.outcome, cleaned.stage) == (CommandOutcome.SUCCEEDED, "cleaned")
    assert await site.volumes() == []


async def test_delete_never_touches_a_running_guest_or_a_domain_with_a_foreign_disk(site: Site) -> None:
    vm, guest = await site.provisioned()
    await site.host.start_domain(guest)
    running = await site.run(
        site.command(CommandKind.DELETE, vm, guest, delete=site.delete_spec(DeletePolicy.DELETE_OWNED))
    )
    await site.host.destroy_domain(guest)
    smaller = await site.run(
        site.command(
            CommandKind.DELETE, vm, guest, delete=site.delete_spec(DeletePolicy.DELETE_OWNED, data_disk_count=0)
        )
    )

    assert running.stage == "not-stopped"
    assert smaller.stage == "foreign-disk"
    assert len(await site.host.list_domains()) == 1
    assert len(await site.volumes()) == 2


async def test_cleanup_needs_a_deleted_vm_a_gone_domain_and_its_own_opt_in(tmp_path: Path) -> None:
    site = Site(tmp_path, cleanup=False, delete=True)
    await site.start()
    vm, guest = await site.provisioned()
    spec = CleanupSpec(storage_pool_uuid=site.pool, data_disk_count=1, has_seed=False)

    early = await site.run(site.command(CommandKind.CLEANUP, vm, guest, cleanup=spec))
    await site.run(site.command(CommandKind.DELETE, vm, guest, delete=site.delete_spec(DeletePolicy.RETAIN)))
    disabled = await site.run(site.command(CommandKind.CLEANUP, vm, guest, cleanup=spec))

    assert early.stage == "rejected"
    assert disabled.stage == "refused"
    assert len(await site.volumes()) == 2
    site.journal.close()


async def test_deletion_is_a_separate_opt_in_and_capabilities_follow_the_flags(tmp_path: Path) -> None:
    site = Site(tmp_path, delete=False, cleanup=False, force_stop=False)
    await site.start()
    vm, guest = await site.provisioned()

    response = await site.run(site.command(CommandKind.DELETE, vm, guest, delete=site.delete_spec(DeletePolicy.RETAIN)))

    assert response.stage == "refused"
    assert await site.volumes() != []
    capabilities = site.executor.capabilities
    assert "vm-configure-v1" in capabilities and "vm-hardware-v1" in capabilities
    assert not {"vm-delete-v1", "vm-retained-cleanup-v1", "vm-force-stop-v1"} & set(capabilities)
    site.journal.close()


def test_a_command_carries_exactly_the_spec_its_kind_needs() -> None:
    base = {
        "command_id": uuid4(),
        "node_id": NODE,
        "project_id": PROJECT,
        "vm_id": uuid4(),
        "libvirt_uuid": uuid4(),
        "generation": 1,
        "deadline_unix_ms": 2_000_000_000_000,
    }
    cleanup = CleanupSpec(storage_pool_uuid=uuid4(), data_disk_count=0, has_seed=False)

    with pytest.raises(ValueError):
        CommandRequest(kind=CommandKind.DELETE, **base)
    with pytest.raises(ValueError):
        CommandRequest(kind=CommandKind.START, cleanup=cleanup, **base)


def snapshot_spec(site: Site, snapshot_id: UUID, **changes: object) -> SnapshotSpec:
    fields: dict[str, object] = {
        "snapshot_id": snapshot_id,
        "storage_pool_uuid": site.pool,
        "data_disk_count": 1,
        "has_seed": False,
    }
    return SnapshotSpec(**(fields | changes))


async def take(site: Site, vm: UUID, guest: UUID, snapshot_id: UUID) -> CommandResponse:
    return await site.run(
        site.command(CommandKind.SNAPSHOT_CREATE, vm, guest, snapshot=snapshot_spec(site, snapshot_id))
    )


async def names(site: Site, guest: UUID) -> list[str]:
    return [s.name for s in await site.host.list_domain_snapshots(guest) if s.name]


async def test_a_snapshot_is_taken_reverted_and_deleted_on_the_stopped_vm(site: Site) -> None:
    vm, guest = await site.provisioned()
    snapshot_id = uuid4()

    created = await take(site, vm, guest, snapshot_id)
    again = await take(site, vm, guest, snapshot_id)
    reverted = await site.run(
        site.command(CommandKind.SNAPSHOT_REVERT, vm, guest, snapshot=snapshot_spec(site, snapshot_id))
    )
    request = site.command(CommandKind.SNAPSHOT_DELETE, vm, guest, snapshot=snapshot_spec(site, snapshot_id))
    deleted = await site.run(request)
    repeated = await site.run(site.command(CommandKind.SNAPSHOT_DELETE, vm, guest, snapshot=request.snapshot))

    assert (created.outcome, created.stage) == (CommandOutcome.SUCCEEDED, "snapshot-created")
    assert again.outcome is CommandOutcome.SUCCEEDED
    assert (reverted.outcome, reverted.stage) == (CommandOutcome.SUCCEEDED, "reverted")
    assert (deleted.stage, repeated.stage) == ("snapshot-deleted", "snapshot-deleted")
    assert await names(site, guest) == []


async def test_only_one_libvirt_snapshot_exists_per_platform_snapshot(site: Site) -> None:
    vm, guest = await site.provisioned()
    snapshot_id = uuid4()

    await take(site, vm, guest, snapshot_id)
    await take(site, vm, guest, snapshot_id)
    await take(site, vm, guest, uuid4())

    assert len(await names(site, guest)) == 2
    assert f"vbsnap-{snapshot_id}" in await names(site, guest)


async def test_snapshots_refuse_running_foreign_and_missing(site: Site) -> None:
    vm, guest = await site.provisioned()
    await site.host.start_domain(guest)
    running = await take(site, vm, guest, uuid4())
    await site.host.destroy_domain(guest)
    foreign = await site.run(
        site.command(CommandKind.SNAPSHOT_CREATE, vm, guest, snapshot=snapshot_spec(site, uuid4(), data_disk_count=0))
    )
    missing = await site.run(
        site.command(CommandKind.SNAPSHOT_REVERT, vm, guest, snapshot=snapshot_spec(site, uuid4()))
    )
    unapproved = await site.run(
        site.command(
            CommandKind.SNAPSHOT_CREATE, vm, guest, snapshot=snapshot_spec(site, uuid4(), storage_pool_uuid=uuid4())
        )
    )

    assert running.stage == "not-stopped" and foreign.stage == "foreign-disk"
    assert (missing.outcome, missing.stage) == (CommandOutcome.FAILED, "missing")
    assert unapproved.stage == "not-approved"
    assert await names(site, guest) == []


async def test_snapshots_are_a_separate_opt_in(tmp_path: Path) -> None:
    site = Site(tmp_path, snapshots=False)
    await site.start()
    vm, guest = await site.provisioned()

    response = await take(site, vm, guest, uuid4())

    assert (response.outcome, response.stage) == (CommandOutcome.FAILED, "refused")
    assert "vm-snapshot-v1" not in site.executor.capabilities
    site.journal.close()


async def test_deleting_a_vm_removes_its_snapshot_metadata_too(site: Site) -> None:
    vm, guest = await site.provisioned()
    await take(site, vm, guest, uuid4())

    response = await site.run(site.command(CommandKind.DELETE, vm, guest, delete=site.delete_spec(DeletePolicy.RETAIN)))

    assert response.outcome is CommandOutcome.SUCCEEDED
    assert await site.host.list_domains() == []


async def test_iso_attach_and_delete_preserves_shared_pool_iso(site: Site) -> None:
    await site.host.create_pool_volume(
        site.pool,
        "<volume><name>shared-debian.iso</name><capacity>10485760</capacity></volume>",
    )
    vm, guest = await site.provisioned()
    iso = IsoSource(
        iso_id=uuid4(),
        sha256="c" * 64,
        file_bytes=10_485_760,
        pool_uuid=site.pool,
        volume_name="shared-debian.iso",
    )
    attached = await site.run(
        site.command(
            CommandKind.CONFIGURE,
            vm,
            guest,
            configure=site.configure_spec(iso=iso),
        )
    )
    assert attached.outcome is CommandOutcome.SUCCEEDED
    domain = await site.host.lookup_domain(guest)
    assert domain.devices is not None
    cdroms = [d for d in domain.devices.disks if d.device == "cdrom"]
    assert len(cdroms) == 1 and getattr(cdroms[0].source, "file", None) == "/pool/shared-debian.iso"

    deleted = await site.run(
        site.command(CommandKind.DELETE, vm, guest, delete=site.delete_spec(DeletePolicy.DELETE_OWNED))
    )
    assert deleted.outcome is CommandOutcome.SUCCEEDED
    assert "shared-debian.iso" in await site.volumes()


async def test_live_iso_mount_replace_and_eject_preserves_other_hardware(tmp_path: Path) -> None:
    from unittest.mock import AsyncMock

    from libvirtpy.client import DomainState

    from virtbyte_agent.domain.hardware import ISO_TARGET
    from virtbyte_contracts.agent import CAPABILITY_ISO_HOTSWAP

    built = Site(tmp_path, online_ops=True)
    await built.start()
    built.host.is_domain_persistent = AsyncMock(return_value=True)  # type: ignore[method-assign]
    try:
        vm, guest = await built.provisioned()
        for volume_name in ("installer-a.iso", "installer-b.iso"):
            await built.host.create_pool_volume(
                built.pool, f"<volume><name>{volume_name}</name><capacity>1024</capacity></volume>"
            )

        before = await built.host.lookup_domain(guest)
        _, before_disks = parts(before)
        assert before_disks[ISO_TARGET].source is None
        assert CAPABILITY_ISO_HOTSWAP in built.executor.capabilities
        await built.host.start_domain(guest)

        for name in ("installer-a.iso", "installer-b.iso", None):
            iso = (
                IsoSource(iso_id=uuid4(), sha256="a" * 64, file_bytes=1024, pool_uuid=built.pool, volume_name=name)
                if name is not None
                else None
            )
            request = built.command(
                CommandKind.CONFIGURE, vm, guest, configure=built.configure_spec(iso=iso, iso_only=True)
            )
            result = await built.run(request)
            assert result.outcome is CommandOutcome.SUCCEEDED, result.message
            domain = await built.host.lookup_domain(guest)
            _, disks = parts(domain)
            assert getattr(disks[ISO_TARGET].source, "file", None) == (f"/pool/{name}" if name else None)
            assert disks["vda"] == before_disks["vda"] and disks["vdb"] == before_disks["vdb"]
            assert domain.vcpu == before.vcpu and domain.memory == before.memory
            assert await built.host.get_domain_state(domain) is DomainState.RUNNING
    finally:
        built.journal.close()


async def test_live_iso_tray_refusal_finishes_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock

    from libvirtpy.rpc.errors import ErrorNumber, LibvirtError

    built = Site(tmp_path, online_ops=True)
    await built.start()
    monkeypatch.setattr(built.host, "is_domain_persistent", AsyncMock(return_value=True))
    try:
        vm, guest = await built.provisioned()
        await built.host.create_pool_volume(
            built.pool, "<volume><name>installer.iso</name><capacity>1024</capacity></volume>"
        )
        await built.host.start_domain(guest)
        update = AsyncMock(
            side_effect=LibvirtError(
                "ошибка операции: превышено время ожидания открытия лотка «sdy»", code=ErrorNumber.OPERATION_FAILED
            )
        )
        monkeypatch.setattr(built.host, "update_domain_device", update)
        iso = IsoSource(
            iso_id=uuid4(), sha256="a" * 64, file_bytes=1024, pool_uuid=built.pool, volume_name="installer.iso"
        )
        request = built.command(
            CommandKind.CONFIGURE, vm, guest, configure=built.configure_spec(iso=iso, iso_only=True)
        )

        result = await built.run(request)
        assert result.outcome is CommandOutcome.FAILED
        assert result.stage == "iso-change-refused"
        assert "unmount" in (result.message or "")
        assert update.await_args is not None
        assert update.await_args.kwargs["flags"] == 7
        assert await built.run(request) == result
        update.assert_awaited_once()
    finally:
        built.journal.close()


async def test_quiesce_thaws_filesystems_even_when_libvirt_fails() -> None:
    from unittest.mock import AsyncMock, MagicMock

    from libvirtpy.client import DomainState

    from virtbyte_agent.services.snapshots import SnapshotHandler

    client = AsyncMock()
    client.get_domain_state.return_value = DomainState.RUNNING
    client.create_domain_snapshot.side_effect = OSError("snapshot error")
    handler = SnapshotHandler(client, frozenset(), True, True)
    domain = MagicMock()
    with pytest.raises(OSError, match="snapshot error"):
        await handler._create_snapshot_with_quiesce(uuid4(), domain, MagicMock(), quiesce=True)
    client.freeze_domain_filesystems.assert_awaited_once_with(domain)
    client.thaw_domain_filesystems.assert_awaited_once_with(domain)
