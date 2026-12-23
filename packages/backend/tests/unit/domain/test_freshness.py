"""
Connectivity states and staleness.
"""

from datetime import UTC, datetime, timedelta

import pytest

from virtbyte_backend.domain.freshness import FreshnessPolicy, NodeFreshness, NodeStatus, is_stale, status_of

POLICY = FreshnessPolicy(timedelta(seconds=30), timedelta(seconds=60))
NOW = datetime(2026, 1, 1, tzinfo=UTC)


def status(seconds_ago: float | None, *, revoked: bool = False, degraded: bool = False) -> NodeStatus:
    seen = None if seconds_ago is None else NOW - timedelta(seconds=seconds_ago)
    return status_of(NodeFreshness(revoked, seen, degraded), NOW, POLICY)


@pytest.mark.parametrize(
    ("seconds_ago", "kwargs", "expected"),
    [
        (None, {}, NodeStatus.JOINING),
        (0, {}, NodeStatus.ONLINE),
        (29.9, {}, NodeStatus.ONLINE),
        (5, {"degraded": True}, NodeStatus.DEGRADED),
        (30, {}, NodeStatus.SUSPECT),
        (59.9, {"degraded": True}, NodeStatus.SUSPECT),
        (60, {}, NodeStatus.OFFLINE),
        (None, {"revoked": True}, NodeStatus.REVOKED),
        (0, {"revoked": True}, NodeStatus.REVOKED),
    ],
)
def test_status_follows_the_age_of_the_last_report(
    seconds_ago: float | None, kwargs: dict[str, bool], expected: NodeStatus
) -> None:
    assert status(seconds_ago, **kwargs) == expected


@pytest.mark.parametrize(
    ("age", "failed", "stale"), [(None, False, True), (5, False, False), (5, True, True), (30, False, True)]
)
def test_data_is_stale_when_old_failed_or_missing(age: float | None, failed: bool, stale: bool) -> None:
    received = None if age is None else NOW - timedelta(seconds=age)

    assert is_stale(received_at=received, failed=failed, now=NOW, policy=POLICY) is stale
