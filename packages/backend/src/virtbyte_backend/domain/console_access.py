"""
Console redemption credentials and worker policy.
"""

from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from virtbyte_backend.domain.clock import Clock

__all__ = ["ConsoleCredentials", "ConsoleHashes", "ConsoleRedemption", "ConsoleWorker"]


@dataclass(frozen=True, slots=True)
class ConsoleCredentials:
    """
    Presented actor and secret browser/session-ticket values.
    """

    actor: str
    ticket: str = field(repr=False)
    browser: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class ConsoleHashes:
    """
    Hashed credentials matched atomically by the console repository.
    """

    actor: str
    ticket_hash: bytes = field(repr=False)
    browser_hash: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class ConsoleRedemption:
    """
    Redeeming worker, current time and signed cross-worker grant policy.
    """

    backend_id: UUID
    now: datetime
    allow_cross_backend: bool


@dataclass(frozen=True, slots=True)
class ConsoleWorker:
    """
    Console backend replica identity, clock and optional shared signing key.
    """

    clock: Clock
    backend_id: UUID
    secret: str | None = field(default=None, repr=False)
