"""
Pure unit tests for Slice 18 backup retention/cron logic and Slice 20 IPAM allocation.
"""

from dataclasses import dataclass
from datetime import UTC, datetime

import pytest

from virtbyte_backend.domain.backups import InvalidCronError, next_cron_run, select_prunable_backups
from virtbyte_backend.domain.networking import InvalidIpRequestError, IpPoolExhaustedError, select_ip_from_cidr


@dataclass
class _FakeBackup:
    name: str
    state: str
    created_at: datetime


def test_select_prunable_backups_keeps_newest_ready_copies() -> None:
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    items = [
        _FakeBackup("old-1", "READY", datetime(2026, 1, 1, 1, tzinfo=UTC)),
        _FakeBackup("old-2", "READY", datetime(2026, 1, 1, 2, tzinfo=UTC)),
        _FakeBackup("failed", "FAILED", datetime(2026, 1, 1, 3, tzinfo=UTC)),
        _FakeBackup("new-1", "READY", datetime(2026, 1, 1, 4, tzinfo=UTC)),
        _FakeBackup("new-2", "READY", datetime(2026, 1, 1, 5, tzinfo=UTC)),
    ]

    pruned = select_prunable_backups(items, retention_count=2)

    assert [b.name for b in pruned] == ["old-2", "old-1"]
    assert t0 < items[0].created_at


def test_next_cron_run_handles_steps_weekdays_and_invalid_expressions() -> None:
    after = datetime(2026, 12, 8, 10, 14, 30, tzinfo=UTC)  # Tuesday

    assert next_cron_run("*/15 * * * 1-5", after) == datetime(2026, 12, 8, 10, 15, tzinfo=UTC)
    assert next_cron_run("0 2 * * 7", after) == datetime(2026, 12, 13, 2, 0, tzinfo=UTC)

    with pytest.raises(InvalidCronError):
        next_cron_run("0 2 * *", after)
    with pytest.raises(InvalidCronError):
        next_cron_run("99 * * * *", after)


def test_select_ip_from_cidr_picks_next_free_and_enforces_conflicts() -> None:
    first = select_ip_from_cidr("10.20.0.0/29", gateway_ip="10.20.0.1", allocated=set())
    second = select_ip_from_cidr("10.20.0.0/29", gateway_ip="10.20.0.1", allocated={"10.20.0.2"})
    explicit = select_ip_from_cidr(
        "10.20.0.0/29", gateway_ip="10.20.0.1", allocated={"10.20.0.2"}, requested_ip="10.20.0.5"
    )

    assert (first, second, explicit) == ("10.20.0.2", "10.20.0.3", "10.20.0.5")

    with pytest.raises(InvalidIpRequestError, match="reserved or allocated"):
        select_ip_from_cidr("10.20.0.0/29", gateway_ip="10.20.0.1", allocated={"10.20.0.2"}, requested_ip="10.20.0.2")

    with pytest.raises(InvalidIpRequestError, match="usable host"):
        select_ip_from_cidr("10.20.0.0/29", gateway_ip="10.20.0.1", allocated=set(), requested_ip="10.20.0.7")

    with pytest.raises(IpPoolExhaustedError):
        select_ip_from_cidr(
            "10.20.0.0/30",
            gateway_ip="10.20.0.1",
            allocated={"10.20.0.2"},
        )
