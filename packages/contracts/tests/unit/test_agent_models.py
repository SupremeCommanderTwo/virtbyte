"""
The observation wire models.
"""

import pytest
from pydantic import ValidationError

from virtbyte_contracts.observation import FilesystemObservation, NodeObservation, VmRuntimeState

HYPERVISOR = {"driver": "QEMU", "libvirt_version": 1, "hypervisor_version": 1, "vms": []}


def host(**overrides: object) -> dict[str, object]:
    return {
        "hostname": "h",
        "os": "Linux",
        "kernel": "6",
        "architecture": "x86_64",
        "cpu_model": "cpu",
        "logical_cpus": 4,
        "memory_total_bytes": 10,
        "memory_available_bytes": 5,
        "uptime_seconds": 1,
        "kvm_present": True,
        "kvm_accessible": True,
        "filesystems": [],
        "interfaces": [],
    } | overrides


def sample(**overrides: object) -> dict[str, object]:
    return {"collected_at_unix_ms": 1, "host": host(), "hypervisor": HYPERVISOR} | overrides


def test_a_valid_sample_is_accepted() -> None:
    observation = NodeObservation.model_validate(sample())

    assert observation.host is not None
    assert observation.host.logical_cpus == 4


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"host": None}, id="host-neither-data-nor-error"),
        pytest.param({"host_error": "boom"}, id="host-data-and-error"),
        pytest.param({"hypervisor": None}, id="hypervisor-neither"),
        pytest.param({"hypervisor_error": "boom"}, id="hypervisor-both"),
        pytest.param({"collected_at_unix_ms": 0}, id="no-timestamp"),
        pytest.param({"host_error": "x" * 257, "host": None}, id="oversized-error"),
        pytest.param({"unexpected": 1}, id="unknown-field"),
    ],
)
def test_an_inconsistent_sample_is_rejected(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        NodeObservation.model_validate(sample(**overrides))


@pytest.mark.parametrize(
    "overrides",
    [
        {"logical_cpus": 0},
        {"logical_cpus": 65_537},
        {"memory_available_bytes": 11},
        {"cpu_usage_percent": 100.1},
        {"cpu_usage_percent": float("nan")},
        {"hostname": "x" * 513},
    ],
)
def test_an_impossible_host_is_rejected(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        NodeObservation.model_validate(sample(host=host(**overrides)))


def test_a_filesystem_cannot_have_more_free_space_than_total() -> None:
    with pytest.raises(ValidationError):
        FilesystemObservation(mount_point="/", total_bytes=1, available_bytes=2)


def test_an_error_alone_is_a_valid_sample() -> None:
    observation = NodeObservation.model_validate(sample(host=None, host_error="host collection failed"))

    assert observation.host_error == "host collection failed"


def test_states_serialize_as_their_names() -> None:
    assert VmRuntimeState.SHUTTING_DOWN.value == "shutting_down"


def test_command_payload_map_is_exhaustive() -> None:
    from virtbyte_contracts.commands import SPEC_FIELD, CommandKind, CommandRequest

    no_payload = {
        CommandKind.CLAIM,
        CommandKind.START,
        CommandKind.SHUTDOWN,
        CommandKind.FORCE_STOP,
        CommandKind.REBOOT,
        CommandKind.FORCE_REBOOT,
    }
    assert set(SPEC_FIELD).isdisjoint(no_payload)
    assert set(SPEC_FIELD) | no_payload == set(CommandKind)
    required = {name for name, field in CommandRequest.model_fields.items() if field.is_required()}
    assert set(SPEC_FIELD.values()) == set(CommandRequest.model_fields) - required - {"browser_media_session_id"}
