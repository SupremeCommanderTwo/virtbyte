"""
``GET /metrics``: aggregate gauges from one database snapshot, plus HTTP metrics.

The endpoint exists only when a token file is configured, and answers only a bearer
token and a trusted ``Host``. Each scrape reads PostgreSQL in one repeatable-read,
read-only transaction, so the numbers agree with each other; collection is bounded in
concurrency, per statement and in total, and a failure is a 503, never a cached or
zero-valued answer. Labels carry only bounded state, kind and collector names: no host
names, ids, projects, users, paths or error text.
"""

import asyncio
import time
from collections import Counter
from datetime import datetime
from typing import Any, Final

from prometheus_client import CollectorRegistry, generate_latest
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector

from virtbyte_backend.db import Database
from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.domain.freshness import FreshnessPolicy, NodeFreshness, NodeStatus, is_stale, status_of
from virtbyte_backend.errors import MetricsBusyError, MetricsUnavailableError
from virtbyte_backend.models import Node
from virtbyte_backend.repositories.metrics import MetricsRepository

__all__ = ["MetricsExporter", "Snapshot"]

STATEMENT_TIMEOUT_MS: Final[int] = 1500
DEADLINE_SECONDS: Final[float] = 3.0
MAX_CONCURRENT_SCRAPES: Final[int] = 2


class MetricsExporter:
    """
    Collect bounded, consistent Prometheus scrapes for this backend application.
    """

    def __init__(
        self, database: Database, policy: FreshnessPolicy, clock: Clock, http_registry: CollectorRegistry
    ) -> None:
        """
        Initialise the exporter and concurrency limit.

        :param database: control-plane database.
        :param policy: node freshness thresholds.
        :param clock: UTC clock source.
        :param http_registry: request metric instruments.
        """
        self._database = database
        self._policy = policy
        self._clock = clock
        self._http_registry = http_registry
        self._slots = asyncio.Semaphore(MAX_CONCURRENT_SCRAPES)

    async def scrape(self) -> bytes:
        """
        Collect the snapshot within the deadline and encode it with the HTTP metrics.

        :raises MetricsBusyError: if all scrape slots are occupied.
        :raises MetricsUnavailableError: if the snapshot fails or runs out of time.
        """
        if self._slots.locked():
            raise MetricsBusyError("too many scrapes")

        started = time.perf_counter()
        try:
            async with self._slots, asyncio.timeout(DEADLINE_SECONDS):
                snapshot = await _snapshot(self._database, self._policy, self._clock())
        except Exception as error:
            raise MetricsUnavailableError("metrics unavailable") from error

        snapshot.duration = time.perf_counter() - started
        registry = CollectorRegistry()
        registry.register(snapshot)
        return generate_latest(registry) + generate_latest(self._http_registry)


class Snapshot(Collector):
    """
    The numbers of one database snapshot, exposed as gauges.
    """

    def __init__(self) -> None:
        """
        Start empty.
        """
        self.nodes: Counter[str] = Counter()
        self.maintenance = 0
        self.observations: Counter[tuple[str, str]] = Counter()
        self.vms: Counter[str] = Counter()

        self.memory_total = self.memory_available = 0
        self.cpu_cores = self.cpu_measured = 0
        self.cpu_busy = 0.0

        self.tasks: Counter[tuple[str, str]] = Counter()
        self.recovery = self.expired_leases = 0
        self.oldest_age = 0.0

        self.reserved_vcpus = self.reserved_memory = self.reserved_disk = 0
        self.images: Counter[str] = Counter()
        self.duration = 0.0

    def collect(self) -> list[GaugeMetricFamily]:
        """
        Describe the snapshot as metric families.

        :return: The snapshot as metric families.
        """
        return [
            _labelled(
                "virtbyte_nodes",
                "Nodes by connectivity state.",
                ["state"],
                {(state.value,): self.nodes[state.value] for state in NodeStatus},
            ),
            _plain("virtbyte_nodes_maintenance", "Nodes excluded from placement.", self.maintenance),
            _labelled(
                "virtbyte_node_observations",
                "Fresh, stale or missing observations of non-revoked nodes.",
                ["collector", "state"],
                {
                    (collector, state): self.observations[(collector, state)]
                    for collector in ("host", "hypervisor")
                    for state in ("fresh", "stale", "missing")
                },
            ),
            _labelled(
                "virtbyte_observed_vms",
                "Observed guests by power state.",
                ["state"],
                {(state,): count for state, count in sorted(self.vms.items())},
            ),
            _plain("virtbyte_host_memory_bytes", "Physical memory of fresh hosts.", self.memory_total),
            _plain("virtbyte_host_memory_available_bytes", "Available memory of fresh hosts.", self.memory_available),
            _plain("virtbyte_host_cpu_cores", "Logical CPUs of fresh hosts.", self.cpu_cores),
            _plain("virtbyte_host_cpu_measured_cores", "CPUs with a usage sample.", self.cpu_measured),
            _plain("virtbyte_host_cpu_busy_cores", "Busy core equivalents.", self.cpu_busy),
            _labelled(
                "virtbyte_tasks",
                "Retained tasks by kind and status.",
                ["kind", "status"],
                {key: count for key, count in sorted(self.tasks.items())},
            ),
            _plain("virtbyte_tasks_recovery_required", "Tasks held for an operator.", self.recovery),
            _plain("virtbyte_task_expired_leases", "Running tasks whose lease expired.", self.expired_leases),
            _plain("virtbyte_task_oldest_active_age_seconds", "Age of the oldest unfinished task.", self.oldest_age),
            _plain("virtbyte_reserved_vcpus", "vCPUs reserved by managed VMs.", self.reserved_vcpus),
            _plain("virtbyte_reserved_memory_bytes", "Memory reserved by managed VMs.", self.reserved_memory),
            _plain("virtbyte_reserved_disk_bytes", "Disk capacity still reserved.", self.reserved_disk),
            _labelled(
                "virtbyte_images",
                "Image versions by state.",
                ["state"],
                {(state,): count for state, count in sorted(self.images.items())},
            ),
            _plain("virtbyte_metrics_collection_duration_seconds", "Snapshot duration.", self.duration),
        ]


def _plain(name: str, documentation: str, value: float) -> GaugeMetricFamily:
    """
    Build an unlabelled gauge.

    :param name: the metric name.
    :param documentation: its help text.
    :param value: its value.
    :return: An unlabelled gauge.
    """
    family = GaugeMetricFamily(name, documentation)
    family.add_metric([], float(value))
    return family


def _labelled(
    name: str, documentation: str, labels: list[str], values: dict[tuple[str, ...], int]
) -> GaugeMetricFamily:
    """
    Build a gauge with bounded labels.

    :param name: the metric name.
    :param documentation: its help text.
    :param labels: the label names.
    :param values: a value for each label combination.
    :return: A gauge with bounded labels.
    """
    family = GaugeMetricFamily(name, documentation, labels=labels)
    for combination, value in values.items():
        family.add_metric(list(combination), float(value))

    return family


async def _snapshot(database: Database, policy: FreshnessPolicy, now: datetime) -> Snapshot:
    """
    Read everything in one repeatable-read, read-only transaction.

    :param database: where the snapshot is read.
    :param policy: the freshness thresholds.
    :param now: the time the scrape started.
    :return: Everything in one repeatable-read, read-only transaction.
    """
    result = Snapshot()
    async with database.transaction() as session:
        reads = MetricsRepository(session)
        await reads.begin_snapshot(STATEMENT_TIMEOUT_MS)

        fresh = _nodes(await reads.nodes(), result, now, policy)
        if fresh:
            result.vms.update(await reads.guest_states(fresh))

        await _tasks(reads, result, now)
        await _reservations(reads, result)

    return result


def _nodes(nodes: list[Node], result: Snapshot, now: datetime, policy: FreshnessPolicy) -> set[object]:
    """
    Count nodes and their observations, and total what fresh hosts report.

    :param nodes: every node.
    :param result: the snapshot being filled.
    :param now: the current time.
    :param policy: the freshness thresholds.
    :return: the ids of nodes whose hypervisor data is fresh.
    """
    fresh_hypervisors: set[object] = set()
    for node in nodes:
        degraded = bool(node.connection_error or node.host_error or node.hypervisor_error)

        state = status_of(NodeFreshness(node.revoked, node.last_seen_at, degraded), now, policy)
        result.nodes[state.value] += 1

        if node.revoked:
            continue

        result.maintenance += int(node.maintenance)

        host_fresh = _fresh(node.host_received_at, node, now, policy)
        hypervisor_fresh = _fresh(node.hypervisor_received_at, node, now, policy)
        _observed(result, "host", node.host, host_fresh)
        _observed(result, "hypervisor", node.hypervisor, hypervisor_fresh)

        if node.hypervisor and hypervisor_fresh:
            fresh_hypervisors.add(node.id)

        if node.host and host_fresh:
            _host_totals(result, node.host)

    return fresh_hypervisors


def _fresh(received: datetime | None, node: Node, now: datetime, policy: FreshnessPolicy) -> bool:
    """
    Tell whether a collector's data counts as fresh.

    :param received: when it last arrived.
    :param node: the node, whose connection state matters.
    :param now: the current time.
    :param policy: the freshness thresholds.
    """
    failed = bool(node.connection_error)
    return not is_stale(received_at=received, failed=failed, now=now, policy=policy)


def _observed(
    result: Snapshot,
    collector: str,
    document: dict[str, Any] | None,
    fresh: bool,
) -> None:
    """
    Classify one collector's data as fresh, stale or missing.

    :param result: the snapshot being filled.
    :param collector: ``host`` or ``hypervisor``.
    :param document: the stored data, if any.
    :param fresh: whether the observation is still current.
    """
    status = "fresh" if fresh else "stale"
    result.observations[(collector, status if document else "missing")] += 1


def _host_totals(result: Snapshot, host: dict[str, Any]) -> None:
    """
    Add one fresh host's memory and CPU to the totals.

    :param result: the snapshot being filled.
    :param host: the stored host observation.
    """
    cores = int(host.get("logical_cpus", 0) or 0)
    result.memory_total += int(host.get("memory_total_bytes", 0) or 0)
    result.memory_available += int(host.get("memory_available_bytes", 0) or 0)
    result.cpu_cores += cores

    usage = host.get("cpu_usage_percent")
    if isinstance(usage, int | float):
        result.cpu_measured += cores
        result.cpu_busy += cores * float(usage) / 100


async def _tasks(reads: MetricsRepository, result: Snapshot, now: datetime) -> None:
    """
    Count tasks by kind and status and find the stalest unfinished one.

    :param reads: the snapshot's queries.
    :param result: the snapshot being filled.
    :param now: the current time.
    """
    result.tasks.update(await reads.task_counts())
    result.recovery = await reads.held_tasks()
    result.expired_leases = await reads.expired_leases(now)

    oldest = await reads.oldest_queued()
    result.oldest_age = (now - oldest).total_seconds() if oldest else 0.0


async def _reservations(reads: MetricsRepository, result: Snapshot) -> None:
    """
    Sum what managed VMs and disks still reserve, and count images by state.

    :param reads: the snapshot's queries.
    :param result: the snapshot being filled.
    """
    result.reserved_vcpus, result.reserved_memory = await reads.reserved_compute()
    result.reserved_disk = await reads.reserved_disk()
    result.images.update(await reads.image_states())
