"""
The placement rules, judged from facts alone.
"""

from uuid import UUID

import pytest

from virtbyte_backend.domain.placement import GIB, Fit, HostFacts, NetworkFacts, PoolFacts, Wanted, best, judge


def host(**changes: object) -> HostFacts:
    fields: dict[str, object] = {
        "node_id": UUID(int=1),
        "online": True,
        "maintenance": False,
        "can_provision": True,
        "can_receive_images": True,
        "can_cloud_init": True,
        "kvm": True,
        "architecture": "x86_64",
        "logical_cpus": 8,
        "memory_total_bytes": 16 * GIB,
        "reserved_vcpus": 0,
        "reserved_memory_bytes": 0,
        "names_in_use": frozenset(),
    }
    return HostFacts(**(fields | changes))  # type: ignore[arg-type]


def pool(**changes: object) -> PoolFacts:
    fields: dict[str, object] = {
        "pool_id": UUID(int=2),
        "kind": "dir",
        "running": True,
        "available_bytes": 100 * GIB,
        "reserved_bytes": 0,
    }
    return PoolFacts(**(fields | changes))  # type: ignore[arg-type]


NETWORK = NetworkFacts(UUID(int=3), active=True)


def wanted(**changes: object) -> Wanted:
    fields: dict[str, object] = {
        "name": "web",
        "vcpus": 2,
        "memory_bytes": 4 * GIB,
        "disk_bytes": 10 * GIB,
        "from_image": False,
        "cloud_init": False,
        "require_kvm": True,
    }
    return Wanted(**(fields | changes))  # type: ignore[arg-type]


def test_a_roomy_candidate_fits_and_reports_the_memory_it_leaves() -> None:
    fit = judge(host(), pool(), NETWORK, wanted())

    assert isinstance(fit, Fit)
    assert fit.remaining_memory == 16 * GIB - GIB - 4 * GIB


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"online": False}, "not online"),
        ({"maintenance": True}, "maintenance"),
        ({"can_provision": False}, "provisioning"),
        ({"kvm": False}, "KVM"),
        ({"architecture": "aarch64"}, "architecture"),
        ({"names_in_use": frozenset({"web"})}, "name"),
        ({"reserved_memory_bytes": 12 * GIB}, "memory"),
        ({"reserved_vcpus": 7}, "CPUs"),
    ],
)
def test_each_host_condition_has_its_own_reason(changes: dict[str, object], reason: str) -> None:
    verdict = judge(host(**changes), pool(), NETWORK, wanted())

    assert isinstance(verdict, str) and reason in verdict


def test_images_need_an_agent_that_can_receive_them_and_kvm_can_be_waived() -> None:
    no_images = judge(host(can_receive_images=False), pool(), NETWORK, wanted(from_image=True))
    waived = judge(host(kvm=False), pool(), NETWORK, wanted(require_kvm=False))

    assert isinstance(no_images, str) and "images" in no_images
    assert isinstance(waived, Fit)


@pytest.mark.parametrize(
    ("pool_changes", "reason"),
    [
        ({"kind": "mpath"}, "storage pool"),
        ({"running": False}, "storage pool"),
        ({"reserved_bytes": 95 * GIB}, "space"),
    ],
)
def test_pool_conditions(pool_changes: dict[str, object], reason: str) -> None:
    verdict = judge(host(), pool(**pool_changes), NETWORK, wanted())

    assert isinstance(verdict, str) and reason in verdict


def test_an_inactive_network_is_refused() -> None:
    verdict = judge(host(), pool(), NetworkFacts(UUID(int=3), active=False), wanted())

    assert isinstance(verdict, str) and "network" in verdict


def test_the_best_fit_leaves_the_most_memory_then_the_lowest_ids() -> None:
    roomy = judge(host(node_id=UUID(int=9)), pool(), NETWORK, wanted())
    tight = judge(host(node_id=UUID(int=1), reserved_memory_bytes=6 * GIB), pool(), NETWORK, wanted())
    twin = judge(host(node_id=UUID(int=5)), pool(), NETWORK, wanted())
    assert isinstance(roomy, Fit) and isinstance(tight, Fit) and isinstance(twin, Fit)

    assert best([tight, roomy, twin]).host.node_id == UUID(int=5)
