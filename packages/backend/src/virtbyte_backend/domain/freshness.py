"""
Connectivity and freshness decisions, shared by the API and the collector.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

__all__ = ["FreshnessPolicy", "NodeFreshness", "NodeStatus", "is_stale", "status_of"]


class NodeStatus(StrEnum):
    """
    Where a node stands, judged by when the backend last heard from it.
    """

    JOINING = "joining"
    ONLINE = "online"
    DEGRADED = "degraded"
    SUSPECT = "suspect"
    OFFLINE = "offline"
    REVOKED = "revoked"


@dataclass(frozen=True, slots=True)
class FreshnessPolicy:
    """
    Thresholds measured with backend time, never with agent clocks.
    """

    suspect_after: timedelta
    offline_after: timedelta


@dataclass(frozen=True, slots=True)
class NodeFreshness:
    """
    Recorded connectivity and degradation facts for one node.
    """

    revoked: bool
    last_seen: datetime | None
    degraded: bool


def status_of(node: NodeFreshness, now: datetime, policy: FreshnessPolicy) -> NodeStatus:
    """
    Decide a node's connectivity state.

    :param node: latest connectivity facts.
    :param now: current time.
    :param policy: freshness thresholds.
    """
    if node.revoked:
        return NodeStatus.REVOKED

    if node.last_seen is None:
        return NodeStatus.JOINING

    silence = now - node.last_seen
    if silence >= policy.offline_after:
        return NodeStatus.OFFLINE

    if silence >= policy.suspect_after:
        return NodeStatus.SUSPECT

    return NodeStatus.DEGRADED if node.degraded else NodeStatus.ONLINE


def is_stale(*, received_at: datetime | None, failed: bool, now: datetime, policy: FreshnessPolicy) -> bool:
    """
    Tell whether one collector's data should be shown as stale.

    :param received_at: when that collector's data last arrived, if ever.
    :param failed: whether its latest attempt failed.
    :param now: the current time.
    :param policy: the freshness thresholds.
    """
    if failed or received_at is None:
        return True

    return now - received_at >= policy.suspect_after
