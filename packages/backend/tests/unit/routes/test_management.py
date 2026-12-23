"""
Force-stop, configuration, rename, deletion and retained-disk cleanup.
"""

import asyncio
from typing import Any

from image_support import needs_sandbox
from provision_support import BASE, Cloud, Json, key, request_body

pytestmark = needs_sandbox

MIB = 1 << 20


async def ready(cloud: Cloud, **changes: object) -> Json:
    """
    Provision a stopped VM and let the scan see it.
    """
    response = await cloud.local.post(f"{BASE}/provision", request_body(cloud.sites[0], **changes), key())
    assert response.status_code == 202, response.text
    await cloud.run()
    await cloud.sites[0].report()
    return await vm(cloud, response.json()["vm_id"])


async def vm(cloud: Cloud, vm_id: str) -> Json:
    page = (await cloud.local.browser.get(f"{BASE}/vms", params={"include_deleted": "true"})).json()
    [found] = [item for item in page["items"] if item["id"] == vm_id]
    result: Json = found
    return result


async def act(cloud: Cloud, found: Json, action: str, body: Json, **headers: str) -> Any:
    return await cloud.local.post(
        f"{BASE}/vms/{found['id']}/{action}", {"expected_generation": found["generation"], **body}, headers or key()
    )


async def run_and_report(cloud: Cloud) -> None:
    await cloud.run()
    await cloud.sites[0].report()


async def task(cloud: Cloud, accepted: Json) -> Json:
    body: Json = (await cloud.local.browser.get(accepted["task_url"])).json()
    return body


async def start(cloud: Cloud, found: Json) -> None:
    response = await cloud.local.post(
        f"{BASE}/vms/{found['id']}/actions", {"operation": "start", "expected_generation": found["generation"]}, key()
    )
    assert response.status_code == 202
    await run_and_report(cloud)


async def usage(cloud: Cloud) -> Json:
    body: Json = (await cloud.local.browser.get(f"{BASE}/usage")).json()
    return body


async def disks(cloud: Cloud) -> list[Json]:
    items: list[Json] = (await cloud.local.browser.get(f"{BASE}/disks")).json()["items"]
    return items


async def test_force_stop_cuts_power_with_a_reason_and_is_idempotent(cloud: Cloud) -> None:
    found = await ready(cloud)
    await start(cloud, found)
    found = await vm(cloud, found["id"])
    headers = key()

    response = await act(cloud, found, "force-stop", {"reason": "guest is hung"}, **headers)
    again = await act(cloud, found, "force-stop", {"reason": "guest is hung"}, **headers)
    await run_and_report(cloud)

    done = await task(cloud, response.json())
    assert response.status_code == 202 and again.json()["replayed"] is True
    assert (done["kind"], done["status"], done["observed_state"]) == ("force_stop", "SUCCEEDED", "stopped")
    assert (await vm(cloud, found["id"]))["desired_power"] == "stopped"
    events = (await cloud.local.browser.get(f"{BASE}/events")).json()["items"]
    assert any(e["action"] == "vm.force_stop" and "hung" in str(e["details"]) for e in events)


async def test_force_stop_replaces_a_graceful_shutdown_that_is_still_waiting(cloud: Cloud) -> None:
    found = await ready(cloud)
    await start(cloud, found)
    found = await vm(cloud, found["id"])
    site = cloud.sites[0]

    async def ignore(*_: object, **__: object) -> None:
        return None

    original = site.hypervisor.shutdown_domain
    site.hypervisor.shutdown_domain = ignore  # type: ignore[method-assign]
    shutdown = await cloud.local.post(
        f"{BASE}/vms/{found['id']}/actions",
        {"operation": "shutdown", "expected_generation": found["generation"]},
        key(),
    )
    await cloud.run()
    waiting = await task(cloud, shutdown.json())
    site.hypervisor.shutdown_domain = original  # type: ignore[method-assign]
    await site.report()
    found = await vm(cloud, found["id"])

    forced = await act(cloud, found, "force-stop", {"reason": "it ignores ACPI"})
    await run_and_report(cloud)

    assert waiting["status"] == "WAITING"
    assert (await task(cloud, shutdown.json()))["status"] == "SUPERSEDED"
    assert (await task(cloud, forced.json()))["status"] == "SUCCEEDED"


async def test_force_stop_needs_the_hosts_opt_in_a_reason_and_a_current_view(cloud: Cloud) -> None:
    found = await ready(cloud)
    await start(cloud, found)
    found = await vm(cloud, found["id"])
    site = cloud.sites[0]

    no_reason = await act(cloud, found, "force-stop", {"reason": " "})
    stale = await cloud.local.post(
        f"{BASE}/vms/{found['id']}/force-stop", {"expected_generation": 1, "reason": "x"}, key()
    )
    await site.report(capabilities=["vm-actions-v1"])
    refused = await act(cloud, found, "force-stop", {"reason": "x"})

    assert no_reason.status_code == 422
    assert stale.status_code == 409
    assert refused.status_code == 409 and "vm-force-stop-v1" in refused.json()["detail"]


async def test_configure_redefines_the_vm_and_settles_the_reservation(cloud: Cloud) -> None:
    found = await ready(cloud, vcpus=4, memory_mib=4096)
    hardware = {"firmware": "efi", "nic_model": "e1000e", "disk_bus": "sata", "rng": True}

    response = await act(cloud, found, "configure", {"vcpus": 2, "memory_mib": 2048, "hardware": hardware})
    during = await vm(cloud, found["id"])
    await run_and_report(cloud)
    after = await vm(cloud, found["id"])

    assert response.status_code == 202
    assert (during["vcpus"], during["memory_bytes"]) == (4, 4096 * MIB)
    assert (after["vcpus"], after["memory_bytes"]) == (2, 2048 * MIB)
    assert after["hardware"]["firmware"] == "efi" and after["hardware"]["rng"] is True
    domain = await cloud.sites[0].hypervisor.lookup_domain(found["libvirt_uuid"])
    assert domain.vcpu is not None and domain.vcpu.value == 2
    assert (await usage(cloud))["used_vcpus"] == 2


async def test_configure_growth_is_reserved_at_once_and_checked_against_limits(cloud: Cloud) -> None:
    found = await ready(cloud, vcpus=2, memory_mib=1024)
    other = await ready(cloud, name="other", vcpus=2, memory_mib=1024)

    too_many_cpus = await act(cloud, found, "configure", {"vcpus": 7, "memory_mib": 1024})
    too_much_memory = await act(cloud, found, "configure", {"vcpus": 2, "memory_mib": 15 * 1024})
    fits = await act(cloud, found, "configure", {"vcpus": 6, "memory_mib": 2048})

    assert too_many_cpus.status_code == 409 and "CPUs" in too_many_cpus.json()["detail"]
    assert too_much_memory.status_code == 409 and "memory" in too_much_memory.json()["detail"]
    assert fits.status_code == 202
    assert (await usage(cloud))["used_vcpus"] == 6 + 2
    assert other["vcpus"] == 2


async def test_configure_respects_the_project_quota(cloud: Cloud) -> None:
    found = await ready(cloud, vcpus=2)
    await cloud.local.post("/api/v1/projects", {"name": "x"})
    from sqlalchemy import update

    from virtbyte_backend.models import Project

    async with cloud.local.services.database.transaction() as session:
        await session.execute(update(Project).values(max_vcpus=3))

    response = await act(cloud, found, "configure", {"vcpus": 4, "memory_mib": 1024})

    assert response.status_code == 409 and "quota" in response.json()["detail"]


async def test_configure_needs_a_stopped_provisioned_vm_and_the_capability(cloud: Cloud) -> None:
    found = await ready(cloud)
    await start(cloud, found)
    running = await vm(cloud, found["id"])
    refused_running = await act(cloud, running, "configure", {"vcpus": 2, "memory_mib": 1024})
    await act(cloud, running, "force-stop", {"reason": "test"})
    await run_and_report(cloud)
    stopped = await vm(cloud, found["id"])
    await cloud.sites[0].report(capabilities=["vm-actions-v1"])

    no_capability = await act(cloud, stopped, "configure", {"vcpus": 2, "memory_mib": 1024})

    assert refused_running.status_code == 409 and "stopped" in refused_running.json()["detail"]
    assert no_capability.status_code == 409 and "vm-configure-v1" in no_capability.json()["detail"]


async def test_concurrent_changes_to_one_vm_let_exactly_one_win(cloud: Cloud) -> None:
    found = await ready(cloud)

    responses = await asyncio.gather(
        *(act(cloud, found, "configure", {"vcpus": 2 + n % 2, "memory_mib": 1024 + n}) for n in range(5))
    )

    assert sorted(r.status_code for r in responses) == [202] + [409] * 4


async def test_rename_changes_only_the_label(cloud: Cloud) -> None:
    found = await ready(cloud)

    response = await act(cloud, found, "rename", {"display_name": "  Web front  "})
    renamed = await vm(cloud, found["id"])

    assert response.status_code == 200
    assert (renamed["display_name"], renamed["name"]) == ("Web front", "web-01")
    assert renamed["generation"] == found["generation"] + 1
    assert (await act(cloud, found, "rename", {"display_name": "x"})).status_code == 409


async def test_delete_with_retain_tombstones_the_vm_and_keeps_its_disks_charged(cloud: Cloud) -> None:
    found = await ready(cloud, data_disks=[{"size_gib": 3}])

    wrong = await act(cloud, found, "delete", {"confirmation_name": "nope", "disks": "retain"})
    response = await act(cloud, found, "delete", {"confirmation_name": "web-01", "disks": "retain"})
    await run_and_report(cloud)

    done = await task(cloud, response.json())
    page = (await cloud.local.browser.get(f"{BASE}/vms")).json()["items"]
    listed = await disks(cloud)
    assert wrong.status_code == 422
    assert (done["kind"], done["status"]) == ("delete", "SUCCEEDED")
    assert page == []
    assert (await vm(cloud, found["id"]))["deleted_at_unix_ms"] is not None
    assert {d["state"] for d in listed} == {"RETAINED"} and len(listed) == 2
    assert all(d["vm_deleted"] and d["vm_name"] == "web-01" for d in listed)
    assert (await usage(cloud))["used_vms"] == 0
    assert await cloud.sites[0].hypervisor.list_domains() == []


async def test_delete_owned_releases_disks_and_the_node_and_name_can_be_reused(cloud: Cloud) -> None:
    found = await ready(cloud, vcpus=8, memory_mib=14 * 1024, disk_gib=90)
    full = await cloud.local.post(f"{BASE}/provision", request_body(cloud.sites[0], name="second", vcpus=1), key())

    response = await act(cloud, found, "delete", {"confirmation_name": "web-01", "disks": "delete_owned"})
    await run_and_report(cloud)
    reused = await cloud.local.post(
        f"{BASE}/provision", request_body(cloud.sites[0], vcpus=8, memory_mib=14 * 1024, disk_gib=90), key()
    )

    assert full.status_code == 409
    assert (await task(cloud, response.json()))["status"] == "SUCCEEDED"
    assert {d["state"] for d in await disks(cloud) if d["vm_deleted"]} == {"RELEASED"}
    assert reused.status_code == 202


async def test_delete_needs_a_stopped_vm_the_typed_display_name_and_is_idempotent(cloud: Cloud) -> None:
    found = await ready(cloud)
    await start(cloud, found)
    running = await vm(cloud, found["id"])
    refused = await act(cloud, running, "delete", {"confirmation_name": "web-01"})
    await act(cloud, running, "force-stop", {"reason": "test"})
    await run_and_report(cloud)
    stopped = await vm(cloud, found["id"])
    await act(cloud, stopped, "rename", {"display_name": "Front"})
    renamed = await vm(cloud, found["id"])
    headers = key()

    by_old_name = await act(cloud, renamed, "delete", {"confirmation_name": "web-01"})
    first = await act(cloud, renamed, "delete", {"confirmation_name": "Front"}, **headers)
    again = await act(cloud, renamed, "delete", {"confirmation_name": "Front"}, **headers)

    assert refused.status_code == 409
    assert by_old_name.status_code == 422
    assert first.json()["task_id"] == again.json()["task_id"] and again.json()["replayed"]


async def test_cleanup_removes_the_retained_disks_of_a_deleted_vm_only(cloud: Cloud) -> None:
    found = await ready(cloud)
    early = await act(cloud, found, "retained-disks/cleanup", {"confirmation_name": "web-01"})
    await act(cloud, found, "delete", {"confirmation_name": "web-01", "disks": "retain"})
    await run_and_report(cloud)
    tomb = await vm(cloud, found["id"])

    wrong = await act(cloud, tomb, "retained-disks/cleanup", {"confirmation_name": "x"})
    response = await act(cloud, tomb, "retained-disks/cleanup", {"confirmation_name": "web-01"})
    await run_and_report(cloud)

    assert early.status_code == 409 and wrong.status_code == 422
    assert (await task(cloud, response.json()))["status"] == "SUCCEEDED"
    assert {d["state"] for d in await disks(cloud)} == {"RELEASED"}
    assert await cloud.sites[0].volumes_left() == []


async def test_a_refused_delete_leaves_the_vm_and_its_reservations_alone(cloud: Cloud) -> None:
    found = await ready(cloud)
    response = await act(cloud, found, "delete", {"confirmation_name": "web-01"})
    from sqlalchemy import select

    from virtbyte_backend.models import OperationTask
    from virtbyte_contracts.commands import CommandOutcome, CommandResponse

    async with cloud.local.services.database.transaction() as session:
        command_id = (
            await session.scalars(select(OperationTask.command_id).where(OperationTask.kind == "delete"))
        ).one()
    cloud.fleet.scripted = [
        CommandResponse(
            command_id=command_id,
            outcome=CommandOutcome.FAILED,
            stage="foreign-disk",
            message="the domain uses a disk the platform did not make",
        )
    ]

    await cloud.run()

    assert (await task(cloud, response.json()))["status"] == "FAILED"
    assert (await vm(cloud, found["id"]))["deleted_at_unix_ms"] is None
    assert {d["state"] for d in await disks(cloud)} == {"READY"}


async def test_hardware_chosen_at_creation_is_recorded_and_built(cloud: Cloud) -> None:
    hardware = {"firmware": "efi", "disk_bus": "scsi", "video": "qxl", "graphics": "none"}

    found = await ready(cloud, hardware=hardware)

    domain = await cloud.sites[0].hypervisor.lookup_domain(found["libvirt_uuid"])
    assert found["hardware"]["firmware"] == "efi"
    assert domain.os is not None and domain.os.firmware == "efi"
    assert domain.devices is not None and domain.devices.graphics == []
    assert {d.target.dev for d in domain.devices.disks if d.target} == {"sda", "sdy"}


async def test_unknown_hardware_choices_are_refused(cloud: Cloud) -> None:
    response = await cloud.local.post(
        f"{BASE}/provision", request_body(cloud.sites[0], hardware={"nic_model": "ne2k_pci"}), key()
    )

    assert response.status_code == 422


async def test_every_management_command_needs_platform_authority(cloud: Cloud) -> None:
    found = await ready(cloud)
    cloud.local.app.dependency_overrides = {}

    from virtbyte_backend.dependencies import current_principal
    from virtbyte_backend.domain.principals import Principal

    async def operator() -> Principal:
        return Principal(user_id=None, display_name="op", platform_admin=False)

    cloud.local.app.dependency_overrides[current_principal] = operator
    try:
        results = [
            (await act(cloud, found, action, body)).status_code
            for action, body in (
                ("rename", {"display_name": "x"}),
                ("force-stop", {"reason": "x"}),
                ("configure", {"vcpus": 1, "memory_mib": 64}),
                ("delete", {"confirmation_name": "web-01"}),
                ("retained-disks/cleanup", {"confirmation_name": "web-01"}),
            )
        ]
    finally:
        cloud.local.app.dependency_overrides = {}

    assert results == [403] * 5


async def test_force_stop_supersedes_running_graceful_shutdown(cloud: Cloud) -> None:
    from uuid import UUID

    from sqlalchemy import update

    from virtbyte_backend.models import OperationTask

    found = await ready(cloud)
    await start(cloud, found)
    found = await vm(cloud, found["id"])

    shutdown = await cloud.local.post(
        f"{BASE}/vms/{found['id']}/actions",
        {"operation": "shutdown", "expected_generation": found["generation"]},
        key(),
    )
    shutdown_id = UUID(shutdown.json()["task_id"])
    async with cloud.local.services.database.transaction() as session:
        await session.execute(
            update(OperationTask).where(OperationTask.id == shutdown_id).values(status="RUNNING", claim_epoch=1)
        )

    found = await vm(cloud, found["id"])
    forced = await act(cloud, found, "force-stop", {"reason": "shutdown stalled"})
    assert forced.status_code == 202, forced.text
    await run_and_report(cloud)

    assert (await task(cloud, shutdown.json()))["status"] == "SUPERSEDED"
    assert (await task(cloud, forced.json()))["status"] == "SUCCEEDED"


async def test_graceful_and_forced_reboots_are_durable_power_cycles(cloud: Cloud) -> None:
    found = await ready(cloud)
    await start(cloud, found)
    found = await vm(cloud, found["id"])
    requested = await act(cloud, found, "actions", {"operation": "reboot"})
    assert requested.status_code == 202, requested.text
    await run_and_report(cloud)
    finished = await task(cloud, requested.json())
    assert (finished["kind"], finished["status"], finished["observed_state"]) == ("reboot", "SUCCEEDED", "running")

    found = await vm(cloud, found["id"])
    headers = key()
    requested = await act(cloud, found, "force-reboot", {"reason": "guest is unresponsive"}, **headers)
    replay = await act(cloud, found, "force-reboot", {"reason": "guest is unresponsive"}, **headers)
    assert requested.status_code == 202 and replay.json()["replayed"] is True
    await run_and_report(cloud)
    finished = await task(cloud, requested.json())
    assert (finished["kind"], finished["status"], finished["observed_state"]) == (
        "force_reboot",
        "SUCCEEDED",
        "running",
    )
    assert (await vm(cloud, found["id"]))["desired_power"] == "running"
