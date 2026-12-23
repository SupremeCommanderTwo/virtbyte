"""
Agent module tests for Slices 29 (live migration), 30 (HA host fencing), and 31 (fault tolerance).
"""

from pathlib import Path
from uuid import UUID, uuid4

import httpx
from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.client.testing import AsyncFakeTransport, FakeLibvirt
from libvirtpy.client.types import DomainState, MigrationFlags
from libvirtpy.xml._shared.storage import Capacity
from libvirtpy.xml.storage import Volume

from virtbyte_agent.domain.hardware import Layout, Paths, build_domain
from virtbyte_agent.lifespan import AgentComponents
from virtbyte_agent.main import create_app
from virtbyte_agent.repositories.journal import CommandJournal
from virtbyte_agent.services.commands import CommandExecutor, CommandPolicy, GuestHandlers
from virtbyte_agent.services.host_lifecycle import HostLifecycleService
from virtbyte_agent.services.lifecycle import Lifecycle, LifecyclePermissions, LifecyclePolicy
from virtbyte_contracts.agent import (
    CAPABILITY_FAULT_TOLERANCE,
    CAPABILITY_HOST_LIFECYCLE,
    CAPABILITY_LIVE_MIGRATION,
    HOST_FENCE_PATH,
    HOST_MIGRATION_PREPARE_PATH,
)
from virtbyte_contracts.commands import (
    CommandKind,
    CommandOutcome,
    CommandRequest,
    FtConfigureSpec,
    HardwareProfile,
    LiveMigrateSpec,
)


def _req(kind: CommandKind, node_id: UUID, vm_id: UUID, libvirt_uuid: UUID, **extras: object) -> CommandRequest:
    return CommandRequest(
        command_id=uuid4(),
        kind=kind,
        node_id=node_id,
        project_id=uuid4(),
        vm_id=vm_id,
        libvirt_uuid=libvirt_uuid,
        generation=2,
        deadline_unix_ms=9_999_999_999_999,
        **extras,
    )


async def test_agent_live_migration_prepare_execute_and_ft(tmp_path: Path) -> None:
    fake = FakeLibvirt()
    client = AsyncLibvirtClient(AsyncFakeTransport(fake))
    pool_uuid = UUID("11111111-1111-1111-1111-111111111111")
    net_uuid = UUID("22222222-2222-2222-2222-222222222222")
    pool = await client.define_pool(
        f"<pool type='dir'><name>shared</name><uuid>{pool_uuid}</uuid><target><path>/pool</path></target></pool>"
    )
    net = await client.define_network(
        f"<network><name>default</name><uuid>{net_uuid}</uuid><forward mode='nat'/><bridge name='virbr0'/></network>"
    )
    await client.start_pool(pool)
    await client.start_network(net)

    vm_id, guest_uuid = uuid4(), uuid4()
    root_vol = f"virtbyte-{vm_id}-root.qcow2"
    await client.create_pool_volume(pool_uuid, Volume(type="file", name=root_vol, capacity=Capacity(value=1 << 30)))
    dom = await client.define_domain(
        build_domain(
            Layout(
                name="mig-vm",
                uuid=guest_uuid,
                vcpus=2,
                memory_mib=512,
                hardware=HardwareProfile(),
                paths=Paths(root=f"/pool/{root_vol}", data=[]),
                network="default",
                mac="52:54:00:aa:bb:11",
                kvm=True,
            )
        )
    )
    await client.start_domain(dom)

    journal = CommandJournal(tmp_path / "ops")
    node_id = uuid4()
    lifecycle = Lifecycle(
        client,
        LifecyclePolicy(
            frozenset({pool_uuid}),
            LifecyclePermissions(
                allow_delete=True,
                allow_cleanup=True,
                allow_online_ops=True,
                allow_live_migration=True,
                allow_fault_tolerance=True,
            ),
            networks=frozenset({net_uuid}),
        ),
        journal=journal,
    )
    executor = CommandExecutor(client, journal, CommandPolicy(node_id), GuestHandlers(lifecycle=lifecycle))
    assert CAPABILITY_LIVE_MIGRATION in executor.capabilities
    assert CAPABILITY_FAULT_TOLERANCE in executor.capabilities

    claim_req = CommandRequest(
        command_id=uuid4(),
        kind=CommandKind.CLAIM,
        node_id=node_id,
        project_id=uuid4(),
        vm_id=vm_id,
        libvirt_uuid=guest_uuid,
        generation=1,
        deadline_unix_ms=9_999_999_999_999,
    )
    claim_res = await executor.execute(claim_req)
    assert claim_res.outcome is CommandOutcome.SUCCEEDED

    ft_req = CommandRequest(
        command_id=uuid4(),
        kind=CommandKind.FT_CONFIGURE,
        node_id=node_id,
        project_id=claim_req.project_id,
        vm_id=vm_id,
        libvirt_uuid=guest_uuid,
        generation=2,
        deadline_unix_ms=9_999_999_999_999,
        ft_configure=FtConfigureSpec(
            action="enable",
            pair_id=uuid4(),
            secondary_node_id=uuid4(),
            secondary_endpoint="https://peer:8443",
        ),
    )
    ft_res = await executor.execute(ft_req)
    assert ft_res.outcome is CommandOutcome.SUCCEEDED
    assert ft_res.stage == "ft-enable"

    dry_mig_req = CommandRequest(
        command_id=uuid4(),
        kind=CommandKind.LIVE_MIGRATE,
        node_id=node_id,
        project_id=claim_req.project_id,
        vm_id=vm_id,
        libvirt_uuid=guest_uuid,
        generation=3,
        deadline_unix_ms=9_999_999_999_999,
        live_migrate=LiveMigrateSpec(
            target_node_id=uuid4(),
            target_endpoint="https://peer:8443",
            target_uri="qemu+tls://peer/system",
            target_pin_sha256_hex="aa" * 32,
            bandwidth_mbps=500,
            max_downtime_ms=150,
            post_copy=True,
            shared_storage_verified=True,
            dry_run=True,
        ),
    )
    dry_res = await executor.execute(dry_mig_req)
    assert dry_res.outcome is CommandOutcome.SUCCEEDED
    assert dry_res.stage.startswith("migration-dry-run-ok")

    live_mig_req = CommandRequest(
        command_id=uuid4(),
        kind=CommandKind.LIVE_MIGRATE,
        node_id=node_id,
        project_id=claim_req.project_id,
        vm_id=vm_id,
        libvirt_uuid=guest_uuid,
        generation=4,
        deadline_unix_ms=9_999_999_999_999,
        live_migrate=LiveMigrateSpec(
            target_node_id=uuid4(),
            target_endpoint="https://peer:8443",
            target_uri="qemu+tls://peer/system",
            target_pin_sha256_hex="aa" * 32,
            shared_storage_verified=True,
            dry_run=False,
        ),
    )
    mig_res = await executor.execute(live_mig_req)
    assert mig_res.outcome is CommandOutcome.SUCCEEDED
    assert mig_res.stage == "migrated"
    assert await client.list_domains() == []
    perform_reqs = [req for req in fake.requests if req.procedure == "domain_migrate_perform3_params"]
    assert len(perform_reqs) == 1
    expected_flags = int(
        MigrationFlags.LIVE
        | MigrationFlags.PEER2PEER
        | MigrationFlags.PERSIST_DEST
        | MigrationFlags.UNDEFINE_SOURCE
        | MigrationFlags.TLS
        | MigrationFlags.AUTO_CONVERGE
    )
    assert perform_reqs[0].arguments["flags"] == expected_flags
    assert perform_reqs[0].arguments["dconnuri"] == "qemu+tls://peer/system"
    journal.close()
    await client.close()


async def test_client_five_step_migration_between_two_daemons() -> None:
    src_fake = FakeLibvirt()
    dst_fake = FakeLibvirt()
    src = AsyncLibvirtClient(AsyncFakeTransport(src_fake))
    dst = AsyncLibvirtClient(AsyncFakeTransport(dst_fake))
    try:
        guest_uuid = uuid4()
        dom = await src.define_domain(
            build_domain(
                Layout(
                    name="two-host-vm",
                    uuid=guest_uuid,
                    vcpus=2,
                    memory_mib=512,
                    hardware=HardwareProfile(),
                    paths=Paths(root="/pool/two.qcow2", data=[]),
                    network="default",
                    mac="52:54:00:aa:bb:44",
                    kvm=True,
                )
            )
        )
        await src.start_domain(dom)

        flags = int(MigrationFlags.LIVE | MigrationFlags.PERSIST_DEST | MigrationFlags.UNDEFINE_SOURCE)
        migrated = await src.migrate_domain(dom, dst, params={"bandwidth": 250}, flags=flags)
        assert migrated is not None and migrated.name == "two-host-vm"
        assert await src.list_domains() == []
        assert await dst.get_domain_state(guest_uuid) == DomainState.RUNNING
        assert [req.procedure for req in dst_fake.requests[:2]] == [
            "domain_migrate_prepare3_params",
            "domain_migrate_finish3_params",
        ]
        assert any(req.procedure == "domain_migrate_confirm3_params" for req in src_fake.requests)
    finally:
        await src.close()
        await dst.close()


async def test_agent_migration_prepare_and_host_fence_routes() -> None:
    fake = FakeLibvirt()
    client = AsyncLibvirtClient(AsyncFakeTransport(fake))
    pool_uuid = UUID("33333333-3333-3333-3333-333333333333")
    pool = await client.define_pool(
        f"<pool type='dir'><name>shared</name><uuid>{pool_uuid}</uuid><target><path>/pool</path></target></pool>"
    )
    await client.start_pool(pool)
    net = await client.define_network(
        "<network><name>default</name><uuid>44444444-4444-4444-4444-444444444444</uuid><forward mode='nat'/></network>"
    )
    await client.start_network(net)

    guest_uuid = uuid4()
    dom = await client.define_domain(
        build_domain(
            Layout(
                name="ha-victim",
                uuid=guest_uuid,
                vcpus=1,
                memory_mib=256,
                hardware=HardwareProfile(),
                paths=Paths(root="/pool/a.qcow2", data=[]),
                network="default",
                mac="52:54:00:aa:bb:22",
                kvm=True,
            )
        )
    )
    await client.start_domain(dom)

    app = create_app(lambda: _dummy_conn(client), AgentComponents(host_lifecycle_factory=HostLifecycleService))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent") as http:
        app.state.host_lifecycle = HostLifecycleService(client)
        app.state.libvirt = client

        prep_ok = await http.post(
            HOST_MIGRATION_PREPARE_PATH,
            json={
                "vm_id": str(uuid4()),
                "libvirt_uuid": str(guest_uuid),
                "vm_name": "ha-victim",
                "source_node_id": str(uuid4()),
                "source_endpoint": "https://src:8443",
                "required_pool_uuids": [str(pool_uuid)],
            },
        )
        assert prep_ok.status_code == 200
        assert prep_ok.json()["ready"] is True
        assert CAPABILITY_HOST_LIFECYCLE

        prep_miss = await http.post(
            HOST_MIGRATION_PREPARE_PATH,
            json={
                "vm_id": str(uuid4()),
                "libvirt_uuid": str(guest_uuid),
                "vm_name": "ha-victim",
                "source_node_id": str(uuid4()),
                "source_endpoint": "https://src:8443",
                "required_pool_uuids": [str(uuid4())],
            },
        )
        assert prep_miss.status_code == 200
        assert prep_miss.json()["ready"] is False

        fence_dry = await http.post(
            HOST_FENCE_PATH,
            json={"reason": "heartbeat lost", "mode": "power_cycle", "dry_run": True},
        )
        assert fence_dry.status_code == 200
        assert fence_dry.json()["fenced"] is False
        assert fence_dry.json()["stopped_vms"] == [str(guest_uuid)]

        fence_real = await http.post(
            HOST_FENCE_PATH,
            json={"reason": "heartbeat lost", "mode": "power_cycle", "dry_run": False},
        )
        assert fence_real.status_code == 200
        assert fence_real.json()["fenced"] is True
        assert fence_real.json()["stopped_vms"] == [str(guest_uuid)]


async def _dummy_conn(client: AsyncLibvirtClient) -> AsyncLibvirtClient:
    return client
