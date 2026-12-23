"""
Helpers shared by the response models.
"""

from datetime import datetime
from typing import Annotated, Final

from pydantic import StringConstraints

from virtbyte_backend.domain.freshness import FreshnessPolicy, is_stale
from virtbyte_backend.models import Node

__all__ = ["MS_PER_SECOND", "ResourceName", "node_observation_stale", "unix_ms", "unix_ms_or_none"]

MS_PER_SECOND: Final[int] = 1000

ResourceName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]


def unix_ms(moment: datetime) -> int:
    """
    Convert a timestamp to milliseconds since the epoch.

    :param moment: the timestamp.
    """
    return int(moment.timestamp() * MS_PER_SECOND)


def unix_ms_or_none(moment: datetime | None) -> int | None:
    """
    Convert a timestamp, if there is one, to milliseconds since the epoch.

    :param moment: the timestamp, or ``None``.
    """
    return None if moment is None else unix_ms(moment)


def node_observation_stale(node: Node, now: datetime, policy: FreshnessPolicy) -> bool:
    """
    Check whether the node's last hypervisor inventory can still be trusted.

    :param node: node whose inventory is read.
    :param now: current timestamp.
    :param policy: observation freshness thresholds.
    """
    failed = node.hypervisor_error is not None or node.connection_error is not None
    return node.revoked or is_stale(received_at=node.hypervisor_received_at, failed=failed, now=now, policy=policy)
