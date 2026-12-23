"""
Pure domain planners for Proactive HA hardware degradation response and Distributed Power Management (DPM).
"""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

__all__ = [
    "DpmCandidate",
    "DpmHostInput",
    "DpmPolicy",
    "DpmVmLoad",
    "HealthSignalInput",
    "ProactiveAction",
    "compute_dpm_recommendations",
    "evaluate_proactive_signal",
]


@dataclass(frozen=True, slots=True)
class HealthSignalInput:
    """
    Normalized hardware or telemetry degradation signal reported for one host.
    """

    node_id: UUID
    node_name: str
    signal_source: str
    severity: str
    summary: str
    in_maintenance: bool


@dataclass(frozen=True, slots=True)
class ProactiveAction:
    """
    Pure Proactive HA response verdict for an incoming host health signal.
    """

    action: str
    should_quarantine: bool
    should_evacuate: bool
    reason: str


@dataclass(frozen=True, slots=True)
class DpmHostInput:
    """
    Normalized host capacity and power-state snapshot for DPM evaluation.
    """

    node_id: UUID
    node_name: str
    power_state: str
    healthy: bool
    maintenance: bool
    total_vcpus: int
    used_vcpus: int
    total_memory_bytes: int
    used_memory_bytes: int


@dataclass(frozen=True, slots=True)
class DpmVmLoad:
    """
    Running guest placement and resource footprint used to check consolidation feasibility.
    """

    vm_id: UUID
    node_id: UUID
    vcpus: int
    memory_bytes: int


@dataclass(frozen=True, slots=True)
class DpmCandidate:
    """
    One DPM standby or wake recommendation produced by pure bin-packing math.
    """

    node_id: UUID
    node_name: str
    action: str
    reason: str
    cluster_load_percent: int
    migrations_planned: int


def evaluate_proactive_signal(
    signal: HealthSignalInput, *, proactive_ha_enabled: bool, proactive_ha_mode: str
) -> ProactiveAction:
    """
    Decide whether a host health degradation signal requires quarantine or full VM evacuation.

    :param signal: incoming hardware or SMART/memory health signal.
    :param proactive_ha_enabled: cluster Proactive HA master toggle.
    :param proactive_ha_mode: ``quarantine`` or ``evacuate``.
    """
    if not proactive_ha_enabled:
        return ProactiveAction(
            action="none",
            should_quarantine=False,
            should_evacuate=False,
            reason="Proactive HA disabled on cluster; signal logged only",
        )

    if signal.in_maintenance:
        return ProactiveAction(
            action="none",
            should_quarantine=False,
            should_evacuate=False,
            reason="Host already in maintenance mode",
        )

    if signal.severity == "critical" and proactive_ha_mode == "evacuate":
        return ProactiveAction(
            action="evacuated",
            should_quarantine=True,
            should_evacuate=True,
            reason=f"Critical {signal.signal_source} degradation on {signal.node_name}: {signal.summary}",
        )

    return ProactiveAction(
        action="quarantined",
        should_quarantine=True,
        should_evacuate=False,
        reason=f"Quarantining {signal.node_name} ({signal.severity} {signal.signal_source}): {signal.summary}",
    )


@dataclass(frozen=True, slots=True)
class DpmPolicy:
    """
    Minimum active hosts and utilization thresholds for DPM.
    """

    min_active_hosts: int
    low_percent: int
    high_percent: int


def compute_dpm_recommendations(
    hosts: Sequence[DpmHostInput], vms: Sequence[DpmVmLoad], policy: DpmPolicy
) -> tuple[int, list[DpmCandidate]]:
    """
    Evaluate cluster utilization and propose standby or wake-up actions.

    :param hosts: cluster host capacity and power state.
    :param vms: running guests across hosts.
    :param policy: active host floor and utilization thresholds.
    """
    active = [h for h in hosts if h.power_state == "active" and h.healthy and not h.maintenance]
    standby = [h for h in hosts if h.power_state == "standby"]
    load_pct = _cluster_load_percent(active)

    recommendations: list[DpmCandidate] = []
    if load_pct > policy.high_percent and standby:
        target = standby[0]
        recommendations.append(
            DpmCandidate(
                node_id=target.node_id,
                node_name=target.node_name,
                action="wake_host",
                reason=f"Cluster load {load_pct}% exceeds high threshold {policy.high_percent}%",
                cluster_load_percent=load_pct,
                migrations_planned=0,
            )
        )
        return load_pct, recommendations

    if load_pct < policy.low_percent and len(active) > policy.min_active_hosts:
        candidate = _pick_standby_candidate(active, vms, high_percent=policy.high_percent)
        if candidate is not None:
            recommendations.append(candidate)

    return load_pct, recommendations


def _cluster_load_percent(hosts: Sequence[DpmHostInput]) -> int:
    """
    Return integer percentage peak between total CPU allocation and total memory usage.

    :param hosts: active healthy cluster hosts.
    :return: Integer percentage peak between total CPU allocation and total memory usage.
    """
    total_vcpus = sum(h.total_vcpus for h in hosts)
    total_mem = sum(h.total_memory_bytes for h in hosts)
    if total_vcpus <= 0 or total_mem <= 0:
        return 0

    cpu_pct = (sum(h.used_vcpus for h in hosts) * 100) // total_vcpus
    mem_pct = (sum(h.used_memory_bytes for h in hosts) * 100) // total_mem
    return max(cpu_pct, mem_pct)


def _pick_standby_candidate(
    active: Sequence[DpmHostInput], vms: Sequence[DpmVmLoad], *, high_percent: int
) -> DpmCandidate | None:
    """
    Identify the lightest active host whose VMs fit onto remaining active hosts safely under ``high_percent``.

    :param active: active healthy cluster hosts.
    :param vms: running VMs across those hosts.
    :param high_percent: maximum target utilization after consolidation.
    """
    load_pct = _cluster_load_percent(active)
    ordered = sorted(active, key=lambda h: (h.used_memory_bytes, h.used_vcpus, h.node_name))
    counts = Counter(vm.node_id for vm in vms)
    total_used_vcpus = sum(host.used_vcpus for host in active)
    total_used_mem = sum(host.used_memory_bytes for host in active)

    for host in ordered:
        others = [other for other in active if other.node_id != host.node_id]
        rem_vcpus = sum(other.total_vcpus for other in others)
        rem_mem = sum(other.total_memory_bytes for other in others)
        if rem_vcpus <= 0 or rem_mem <= 0:
            continue

        projected_pct = max((total_used_vcpus * 100) // rem_vcpus, (total_used_mem * 100) // rem_mem)
        if projected_pct <= high_percent:
            return _standby_candidate(host, (load_pct, projected_pct, high_percent), counts[host.node_id])

    return None


def _standby_candidate(host: DpmHostInput, loads: tuple[int, int, int], evac_count: int) -> DpmCandidate:
    """
    Describe the candidate power-saving recommendation.

    :param host: candidate standby host.
    :param loads: current load, projected load and high limit percentages.
    :param evac_count: number of guests to migrate.
    :return: The candidate power-saving recommendation.
    """
    load_pct, projected_pct, high_percent = loads
    return DpmCandidate(
        node_id=host.node_id,
        node_name=host.node_name,
        action="enter_standby",
        reason=(
            f"Cluster load {load_pct}% < {projected_pct}% post-consolidation limit "
            f"({high_percent}%); safe to power-save {host.node_name}"
        ),
        cluster_load_percent=load_pct,
        migrations_planned=evac_count,
    )
