"""
The collector: bounded, resilient polling.
"""

import asyncio
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from harness import LocalBackend

from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.integrations.agent.base import AgentAddress
from virtbyte_backend.models import DEFAULT_CLUSTER_ID, Node
from virtbyte_backend.services.nodes import NodeService
from virtbyte_backend.workers.collector import AgentObserver, Collector, CollectorOptions
from virtbyte_contracts.agent import CAPABILITY_DOMAIN_OBSERVATION
from virtbyte_contracts.observation import HypervisorObservation, NodeObservation, ObservedVm, VmRuntimeState


def collector(local: LocalBackend, agents: AgentObserver, *, interval: float, concurrency: int) -> Collector:
    state = local.app.state
    return Collector(
        state.database, agents, CollectorOptions(state.policy, state.clock, interval=interval, concurrency=concurrency)
    )


SAMPLE = NodeObservation.model_validate(
    {"collected_at_unix_ms": 1, "host_error": "no host", "hypervisor_error": "no hypervisor"}
)


class StubAgents:
    """
    Answers per endpoint, and tracks how many calls overlap.
    """

    def __init__(self, failing: set[str] | None = None) -> None:
        self.failing = failing or set()
        self.calls: list[str] = []
        self.active = 0
        self.peak = 0

    async def observe(self, endpoint: str, *, pin: bytes) -> NodeObservation:
        self.calls.append(endpoint)
        self.active += 1
        self.peak = max(self.peak, self.active)
        await asyncio.sleep(0.02)
        self.active -= 1
        if endpoint in self.failing:
            raise AgentError("unreachable")
        return SAMPLE


async def add(local: LocalBackend, number: int, *, revoked: bool = False) -> UUID:
    node = Node(
        cluster_id=DEFAULT_CLUSTER_ID,
        name=f"n{number}",
        endpoint=f"https://10.0.0.{number}:8443",
        certificate_sha256=bytes([number]) * 32,
        revoked=revoked,
    )
    async with local.services.database.transaction() as session:
        session.add(node)
    return node.id


async def test_every_active_node_is_polled_and_revoked_ones_are_not(local: LocalBackend) -> None:
    await add(local, 1)
    await add(local, 2)
    await add(local, 3, revoked=True)
    agents = StubAgents()

    await collector(local, agents, interval=1, concurrency=4).poll_once()

    assert sorted(agents.calls) == ["https://10.0.0.1:8443", "https://10.0.0.2:8443"]


async def test_one_unreachable_node_does_not_stop_the_others(local: LocalBackend) -> None:
    good, bad = await add(local, 1), await add(local, 2)
    agents = StubAgents(failing={"https://10.0.0.2:8443"})

    await collector(local, agents, interval=1, concurrency=4).poll_once()

    fine = await local.services.nodes.get_node(good)
    broken = await local.services.nodes.get_node(bad)
    assert fine.summary.last_seen_at_unix_ms is not None and fine.connection_error is None
    assert broken.summary.last_seen_at_unix_ms is None and broken.connection_error == "unreachable"


async def test_concurrency_is_bounded(local: LocalBackend) -> None:
    for number in range(1, 9):
        await add(local, number)
    agents = StubAgents()

    await collector(local, agents, interval=1, concurrency=3).poll_once()

    assert agents.peak == 3


async def test_the_loop_survives_a_failing_round_and_stops_on_request(
    local: LocalBackend, monkeypatch: pytest.MonkeyPatch
) -> None:
    await add(local, 1)
    agents = StubAgents()
    looping = collector(local, agents, interval=0.01, concurrency=1)
    original = NodeService.active_nodes
    failures = {"left": 1}

    async def flaky(service: NodeService) -> list[Node]:
        if failures["left"]:
            failures["left"] -= 1
            raise RuntimeError("database hiccup")
        return await original(service)

    monkeypatch.setattr(NodeService, "active_nodes", flaky)
    looping.start()
    await asyncio.sleep(0.15)
    await looping.stop()

    assert agents.calls
    assert failures["left"] == 0


async def test_poll_node_polls_active_and_skips_revoked_or_unknown(local: LocalBackend) -> None:
    good = await add(local, 1)
    revoked = await add(local, 2, revoked=True)
    agents = StubAgents()
    col = collector(local, agents, interval=1, concurrency=2)

    assert await col.poll_node(good) is True
    assert await col.poll_node(revoked) is False
    assert await col.poll_node(UUID(int=0)) is False
    assert agents.calls == ["https://10.0.0.1:8443"]


async def test_incremental_domain_refresh_preserves_other_domains(local: LocalBackend) -> None:
    node_id = await add(local, 1)
    first = ObservedVm(uuid=uuid4(), name="first", state=VmRuntimeState.STOPPED, vcpus=1, memory_bytes=1024)
    second = first.model_copy(update={"uuid": uuid4(), "name": "second"})
    sample = NodeObservation(
        collected_at_unix_ms=1,
        capabilities=[CAPABILITY_DOMAIN_OBSERVATION],
        host_error="no host",
        hypervisor=HypervisorObservation(driver="QEMU", libvirt_version=1, hypervisor_version=1, vms=[first, second]),
    )

    class DomainAgents(StubAgents):
        async def observe(self, endpoint: str, *, pin: bytes) -> NodeObservation:
            self.calls.append(endpoint)
            return sample

        async def observe_domain(self, address: AgentAddress, domain_uuid: UUID) -> ObservedVm:
            assert domain_uuid == first.uuid and address.endpoint == "https://10.0.0.1:8443"
            return first.model_copy(update={"state": VmRuntimeState.RUNNING})

    agents = DomainAgents()
    col = collector(local, agents, interval=1, concurrency=2)
    await col.poll_once()
    before = await local.services.nodes.get_node(node_id)
    local.clock.advance(timedelta(seconds=1))
    assert await col.poll_domain(node_id, first.uuid)
    after = await local.services.nodes.get_node(node_id)
    assert before.hypervisor_received_at_unix_ms == after.hypervisor_received_at_unix_ms
    assert after.hypervisor is not None
    assert {vm.uuid: vm.state for vm in after.hypervisor.vms} == {
        first.uuid: VmRuntimeState.RUNNING,
        second.uuid: VmRuntimeState.STOPPED,
    }
    assert len(agents.calls) == 1
