"""
The hypervisor collector, over a fake daemon with the few extra answers it needs.
"""

from libvirtpy.client import AsyncLibvirtClient
from libvirtpy.client.testing import AsyncFakeTransport
from libvirtpy.rpc.protocol.types import StoragePoolGetInfoRet
from libvirtpy.xml.capabilities import Capabilities
from libvirtpy.xml.domain import Domain

from virtbyte_agent.collectors.hypervisor import collect_hypervisor
from virtbyte_contracts.observation import VmRuntimeState

CAPABILITIES = """
<capabilities>
  <host><uuid>6f5b1d76-0a7e-4a3c-9d38-1a6a3e9d2a11</uuid>
    <cpu><arch>x86_64</arch></cpu></host>
  <guest>
    <os_type>hvm</os_type>
    <arch name='x86_64'>
      <wordsize>64</wordsize>
      <domain type='qemu'/>
      <domain type='{type}'/>
    </arch>
  </guest>
</capabilities>
"""


class StubbedClient(AsyncLibvirtClient):
    """
    A client over the fake daemon that also answers the host-level queries.
    """

    def __init__(self, domain_type: str) -> None:
        super().__init__(AsyncFakeTransport())
        self._type = domain_type

    async def get_driver_type(self) -> str:
        return "QEMU"

    async def get_library_version(self) -> int:
        return 11_006_000

    async def get_version(self) -> int:
        return 10_001_005

    async def get_capabilities(self) -> Capabilities:
        return Capabilities.from_xml(CAPABILITIES.format(type=self._type))


async def client_with_vm(domain_type: str = "kvm") -> StubbedClient:
    client = StubbedClient(domain_type)
    await client.define_domain(
        Domain.from_xml(
            "<domain type='kvm'><name>vm1</name><memory unit='MiB'>512</memory>"
            "<vcpu>2</vcpu><os><type>hvm</type></os></domain>"
        )
    )
    return client


async def test_domains_are_described_with_bytes_and_a_runtime_state() -> None:
    client = await client_with_vm()

    observation = await collect_hypervisor(client)

    [vm] = observation.vms
    assert (vm.name, vm.vcpus, vm.memory_bytes) == ("vm1", 2, 512 * 1024 * 1024)
    assert vm.state is VmRuntimeState.STOPPED
    assert observation.driver == "QEMU"
    assert observation.libvirt_version == 11_006_000


async def test_kvm_support_is_read_from_the_capabilities() -> None:
    with_kvm = await collect_hypervisor(await client_with_vm("kvm"))
    without = await collect_hypervisor(await client_with_vm("xen"))

    assert with_kvm.kvm_supported is True
    assert without.kvm_supported is False


POOL = "<pool type='dir'><name>images</name><target><path>/var/lib/images</path></target></pool>"


class PoolClient(StubbedClient):
    """
    A client whose fake daemon is taught to describe pools.
    """

    async def get_pool_info(self, pool: object) -> StoragePoolGetInfoRet:
        return StoragePoolGetInfoRet(state=2, capacity=1000, allocation=400, available=600)


async def test_storage_pools_are_described_with_their_capacity() -> None:
    client = PoolClient("kvm")
    await client.define_pool(POOL)

    observation = await collect_hypervisor(client)

    [pool] = observation.storage_pools
    assert (pool.name, pool.type, pool.state) == ("images", "dir", "running")
    assert (pool.capacity_bytes, pool.allocation_bytes, pool.available_bytes) == (1000, 400, 600)
    assert pool.target_path == "/var/lib/images"
    assert observation.storage_error is None


async def test_a_failing_pool_query_is_reported_without_hiding_the_vms() -> None:
    client = await client_with_vm()
    await client.define_pool(POOL)

    observation = await collect_hypervisor(client)

    assert [vm.name for vm in observation.vms] == ["vm1"]
    assert observation.storage_pools == []
    assert observation.storage_error is not None
    assert "storage collection failed" in observation.storage_error


class NetworkClient(StubbedClient):
    """
    A client whose fake daemon is taught to say whether networks are active.
    """

    async def is_network_active(self, network: object) -> bool:
        return True


async def test_networks_are_described_with_their_bridge_and_state() -> None:
    client = NetworkClient("kvm")
    await client.define_network("<network><name>lan</name><forward mode='nat'/><bridge name='virbr7'/></network>")

    observation = await collect_hypervisor(client)

    [network] = observation.networks
    assert (network.name, network.active, network.bridge) == ("lan", True, "virbr7")
    assert network.forward_mode == "nat"
    assert observation.network_error is None


async def test_a_failing_network_query_is_reported_without_hiding_the_vms() -> None:
    client = await client_with_vm()
    await client.define_network("<network><name>lan</name></network>")

    observation = await collect_hypervisor(client)

    assert [vm.name for vm in observation.vms] == ["vm1"]
    assert observation.networks == []
    assert "network collection failed" in (observation.network_error or "")


class StatsClient(StubbedClient):
    """
    A client returning bulk domain telemetry counters from ``get_all_domain_stats``.
    """

    def __init__(self, stats: dict[str, dict[str, int | float | bool | str]]) -> None:
        super().__init__("kvm")
        self._stats = stats

    async def get_all_domain_stats(
        self, stats: int = 0, *, flags: int = 0
    ) -> dict[str, dict[str, int | float | bool | str]]:
        return self._stats


async def test_bulk_domain_stats_populate_vm_telemetry_and_fallbacks() -> None:
    client = StatsClient(
        {
            "vm1": {
                "cpu.time": 2_500_000_000,
                "balloon.rss": 131_072,
                "block.count": 2,
                "block.0.rd.bytes": 4096,
                "block.0.wr.bytes": 1024,
                "block.1.rd.bytes": 512,
                "block.1.wr.bytes": 256,
                "net.count": 1,
                "net.0.rx.bytes": 8192,
                "net.0.tx.bytes": 2048,
            }
        }
    )
    await client.define_domain(
        Domain.from_xml(
            "<domain type='kvm'><name>vm1</name><memory unit='MiB'>512</memory>"
            "<vcpu>2</vcpu><os><type>hvm</type></os></domain>"
        )
    )

    observation = await collect_hypervisor(client)

    [vm] = observation.vms
    assert vm.cpu_time_ns == 2_500_000_000
    assert vm.memory_used_bytes == 131_072 * 1024
    assert vm.disk_read_bytes == 4608
    assert vm.disk_write_bytes == 1280
    assert vm.net_rx_bytes == 8192
    assert vm.net_tx_bytes == 2048


async def test_balloon_available_unused_fallback_and_unsupported_stats_resilience() -> None:
    balloon_client = StatsClient({"vm1": {"balloon.available": 262_144, "balloon.unused": 65_536}})
    await balloon_client.define_domain(
        Domain.from_xml(
            "<domain type='kvm'><name>vm1</name><memory unit='MiB'>512</memory>"
            "<vcpu>2</vcpu><os><type>hvm</type></os></domain>"
        )
    )
    obs = await collect_hypervisor(balloon_client)
    assert obs.vms[0].memory_used_bytes == (262_144 - 65_536) * 1024

    from libvirtpy.rpc.errors import NotSupportedError

    class UnsupportedStatsClient(StubbedClient):
        async def get_all_domain_stats(
            self, stats: int = 0, *, flags: int = 0
        ) -> dict[str, dict[str, int | float | bool | str]]:
            raise NotSupportedError("unsupported")

    unsupported = UnsupportedStatsClient("kvm")
    await unsupported.define_domain(
        Domain.from_xml(
            "<domain type='kvm'><name>vm1</name><memory unit='MiB'>512</memory>"
            "<vcpu>2</vcpu><os><type>hvm</type></os></domain>"
        )
    )
    fallback = await collect_hypervisor(unsupported)
    assert [vm.name for vm in fallback.vms] == ["vm1"]
    assert fallback.vms[0].disk_read_bytes is None
