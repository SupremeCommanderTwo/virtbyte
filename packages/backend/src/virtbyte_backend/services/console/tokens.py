"""
Console grant dataclasses, agent screenshot protocol, and HMAC token helpers.
"""

import hashlib
import hmac
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from virtbyte_backend.models import ConsoleSession
from virtbyte_contracts.console import DEFAULT_SCREEN, ConsoleProtocol

__all__ = ["ConsoleAgentPort", "ConsoleTarget", "Granted", "hash_secret", "sign_grant"]


@dataclass(frozen=True, slots=True)
class Granted:
    """
    A new grant and the secret that redeems it, shown once.
    """

    session: ConsoleSession
    ticket: str


@dataclass(frozen=True, slots=True)
class ConsoleTarget:
    """
    Where a redeemed session is relayed to.
    """

    endpoint: str
    pin: bytes
    node_id: UUID
    libvirt_uuid: UUID
    vm_generation: int
    protocol: ConsoleProtocol = "vnc"

    def same_connection(self, other: ConsoleTarget) -> bool:
        """
        Compare live connection identity independently of later VM operation generations.

        :param other: Revalidated console destination.
        :return: Whether it still identifies the original pinned guest endpoint.
        """
        return (
            self.endpoint == other.endpoint
            and self.pin == other.pin
            and self.node_id == other.node_id
            and self.libvirt_uuid == other.libvirt_uuid
            and self.protocol == other.protocol
        )


class ConsoleAgentPort(Protocol):
    """
    Agent calls needed for on-demand guest framebuffer screenshots.
    """

    async def vm_screenshot(
        self, endpoint: str, *, pin: bytes, vm_uuid: UUID, screen: int = DEFAULT_SCREEN
    ) -> tuple[bytes, str]:
        """
        Capture a guest framebuffer screenshot from a console-capable host agent.

        :param endpoint: agent HTTPS origin URL.
        :param pin: pinned agent leaf certificate SHA-256 bytes.
        :param vm_uuid: domain libvirt UUID.
        :param screen: display screen index.
        """
        ...


def hash_secret(secret: str) -> bytes:
    """
    Return the SHA-256 of a ticket or browser cookie value.

    :param secret: the ticket or browser cookie string.
    :return: The SHA-256 of a ticket or browser cookie value.
    """
    return hashlib.sha256(secret.encode()).digest()


def sign_grant(secret: bytes, record: ConsoleSession) -> bytes:
    """
    Compute HMAC-SHA256 binding a console grant for cross-worker verification.

    :param secret: cluster-shared HMAC key.
    :param record: console session with all security-binding fields populated.
    :return: HMAC-SHA256 binding a console grant for cross-worker verification.
    """
    mac = hmac.new(secret, digestmod=hashlib.sha256)
    mac.update(record.id.bytes + record.project_id.bytes + record.vm_id.bytes + record.node_id.bytes)
    mac.update(record.generation.to_bytes(8, "big"))
    mac.update(
        record.actor.encode("utf-8")
        + b"\x00"
        + record.protocol.encode("utf-8")
        + b"\x00"
        + record.browser_hash
        + record.ticket_hash
    )
    return mac.digest()
