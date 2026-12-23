"""
Pure domain planning logic for vSphere-style vApp multi-tier startup, reverse shutdown, and snapshots.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import groupby
from typing import Final, Literal
from uuid import UUID

from virtbyte_backend.domain.bulk_vm import BulkVmOperation

__all__ = ["VappPlanMember", "VappPlanStep", "build_vapp_plan"]

DEFAULT_BUILD_VAPP_PLAN_SHUTDOWN_ACTION: Final = "shutdown"

VappDirection = Literal["start", "stop", "snapshot"]


@dataclass(frozen=True, slots=True)
class VappPlanMember:
    """
    Immutable member VM configuration fed into vApp tier ordering calculations.
    """

    vm_id: UUID
    vm_name: str
    boot_order: int
    start_delay_seconds: int
    stop_delay_seconds: int
    wait_for_guest: bool
    startup_action: str


@dataclass(frozen=True, slots=True)
class VappPlanStep:
    """
    One ordered action in a vApp boot, shutdown, or snapshot execution schedule.
    """

    tier_index: int
    boot_order: int
    vm_id: UUID
    vm_name: str
    operation: BulkVmOperation
    delay_seconds: int
    cumulative_delay_seconds: int
    wait_for_guest: bool


def build_vapp_plan(
    members: Sequence[VappPlanMember],
    *,
    direction: VappDirection,
    shutdown_action: str = DEFAULT_BUILD_VAPP_PLAN_SHUTDOWN_ACTION,
) -> list[VappPlanStep]:
    """
    Compute an ordered multi-tier execution plan with cumulative durable task delays.

    Start sequences ascend by ``boot_order`` (Tier 1 -> Tier 2 -> ...), while stop sequences
    execute in reverse tier order (highest ``boot_order`` down to Tier 1). Members with
    ``startup_action == 'none'`` are skipped during power start and stop plans.

    :param members: configured vApp VM members.
    :param direction: orchestration direction (``start``, ``stop``, or ``snapshot``).
    :param shutdown_action: power-off operation used on stop (``shutdown`` or ``poweroff``).
    :return: An ordered multi-tier execution plan with cumulative durable task delays.
    """
    eligible = [m for m in members if direction == "snapshot" or m.startup_action != "none"]
    if not eligible:
        return []

    reverse = direction == "stop"
    sorted_members = sorted(eligible, key=lambda m: (-m.boot_order if reverse else m.boot_order, m.vm_name.lower()))
    tiers = sorted({m.boot_order for m in sorted_members}, reverse=reverse)
    tier_index_map = {order: idx + 1 for idx, order in enumerate(tiers)}

    operation: BulkVmOperation = "snapshot"
    if direction == "start":
        operation = "start"
    elif direction == "stop":
        operation = "force_stop" if shutdown_action == "poweroff" else "shutdown"

    tier_delays = _tier_delays(sorted_members, direction)

    steps: list[VappPlanStep] = []
    for member in sorted_members:
        t_idx = tier_index_map[member.boot_order]
        step_delay = _step_delay(member, direction, t_idx)

        steps.append(
            VappPlanStep(
                tier_index=t_idx,
                boot_order=member.boot_order,
                vm_id=member.vm_id,
                vm_name=member.vm_name,
                operation=operation,
                delay_seconds=step_delay,
                cumulative_delay_seconds=tier_delays[member.boot_order],
                wait_for_guest=member.wait_for_guest and direction == "start",
            )
        )

    return steps


def _tier_delays(members: Sequence[VappPlanMember], direction: VappDirection) -> dict[int, int]:
    """
    Calculate cumulative delays for each ordered tier.

    :param members: Eligible members sorted in execution order.
    :param direction: Orchestration direction.
    :return: Cumulative delay in seconds keyed by boot order.
    """
    reverse = direction == "stop"
    tier_delays: dict[int, int] = {}
    cumulative = 0
    for idx, (order, tier_members) in enumerate(groupby(members, key=lambda member: member.boot_order)):
        step_delay = 0
        if direction != "snapshot" and idx != 0:
            step_delay = max(
                (m.stop_delay_seconds if reverse else m.start_delay_seconds for m in tier_members),
                default=0,
            )

        cumulative += step_delay
        tier_delays[order] = cumulative

    return tier_delays


def _step_delay(member: VappPlanMember, direction: VappDirection, tier_index: int) -> int:
    """
    Return a guest's delay outside the first tier of a power operation.

    :param member: configured guest.
    :param direction: plan operation direction.
    :param tier_index: one-based tier index.
    :return: A guest's delay outside the first tier of a power operation.
    """
    if direction == "snapshot" or tier_index == 1:
        return 0

    return member.stop_delay_seconds if direction == "stop" else member.start_delay_seconds
