"""
Guest agent RPC failures expose actionable errors.
"""

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from libvirtpy.rpc.errors import LibvirtError

from virtbyte_agent.domain.operation_errors import HypervisorError, OperationConflictError
from virtbyte_agent.services.guest_device import GuestDeviceService


@pytest.mark.parametrize("code", [86, 97])
async def test_unresponsive_guest_agent(code: int) -> None:
    client = AsyncMock()
    client.list_domain_interface_addresses.side_effect = LibvirtError("private diagnostic", code=code)
    service = GuestDeviceService(client, allow_guest_agent=True, allow_host_devices=False)

    with pytest.raises(OperationConflictError, match="QEMU Guest Agent is not responding"):
        await service.inspect_guest(uuid4())


async def test_unconfigured_guest_agent() -> None:
    client = AsyncMock()
    client.list_domain_interface_addresses.side_effect = LibvirtError(
        "аргумент не поддерживается: Агент гостя QEMU не настроен", code=74
    )
    service = GuestDeviceService(client, allow_guest_agent=True, allow_host_devices=False)

    with pytest.raises(OperationConflictError, match="QEMU Guest Agent is not configured for this VM"):
        await service.inspect_guest(uuid4())


async def test_unexpected_libvirt_failure_is_safe() -> None:
    client = AsyncMock()
    client.list_domain_interface_addresses.side_effect = LibvirtError("private diagnostic")
    service = GuestDeviceService(client, allow_guest_agent=True, allow_host_devices=False)

    with pytest.raises(HypervisorError) as caught:
        await service.inspect_guest(uuid4())

    assert "private diagnostic" not in str(caught.value)
