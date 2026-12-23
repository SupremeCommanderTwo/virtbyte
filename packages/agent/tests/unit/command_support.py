"""
Build fresh commands for agent service tests.
"""

from uuid import UUID, uuid4

from virtbyte_contracts.commands import CommandKind, CommandRequest


def make_command(kind: CommandKind, vm_id: UUID, libvirt_uuid: UUID, **extras: object) -> CommandRequest:
    return CommandRequest(
        command_id=uuid4(),
        kind=kind,
        node_id=uuid4(),
        project_id=uuid4(),
        vm_id=vm_id,
        libvirt_uuid=libvirt_uuid,
        generation=1,
        deadline_unix_ms=9_999_999_999_999,
        **extras,
    )
