"""
Bulk VM permissions and power observations.
"""

from virtbyte_backend.domain.bulk_vm import effective_power, required_permission


def test_bulk_permissions() -> None:
    assert required_permission("start") == "vm.operate"
    assert required_permission("shutdown") == "vm.operate"
    assert required_permission("force_stop") == "vm.force_stop"
    assert required_permission("snapshot") == "vm.snapshot"


def test_observation_takes_precedence_over_intent() -> None:
    assert effective_power("running", "stopped") == "running"
    assert effective_power("paused", "running") == "paused"
    assert effective_power(None, "running") == "running"
    assert effective_power(None, "unknown") == "stopped"
