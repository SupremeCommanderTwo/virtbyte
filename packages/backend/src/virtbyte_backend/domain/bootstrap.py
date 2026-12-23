"""
Where a new agent is reached, and the command that enrolls it.
"""

from dataclasses import dataclass
from typing import Final

from virtbyte_backend.errors import InvalidRequestError

__all__ = ["BootstrapEndpoints", "EnrollmentTarget"]

STATE_DIR: Final[str] = "/var/lib/virtbyte-agent"


@dataclass(frozen=True, slots=True)
class BootstrapEndpoints:
    """
    The URLs an invitation hands out, by the kind of node it is for.
    """

    agent_local_url: str
    enrollment_local_url: str
    enrollment_public_url: str | None

    def agent_url(self, kind: str, given: str | None) -> str:
        """
        Return where the backend will call the agent.

        :param kind: ``local`` or ``remote``.
        :param given: the URL the caller gave, if any.
        :raises InvalidRequestError: if a remote agent gave no URL.
        :return: Where the backend will call the agent.
        """
        if kind == "remote" and given is None:
            raise InvalidRequestError("agent_url is required")

        return given or self.agent_local_url

    def install_command(self, kind: str, pin: str) -> str:
        """
        Return the command that enrolls an agent of this kind with an invitation's token.

        :param kind: ``local`` or ``remote``.
        :param pin: the fingerprint the agent must pin for the enrollment listener.
        :return: The command that enrolls an agent of this kind with an invitation's token.
        """
        return (
            f"virtbyte-agent enroll --endpoint {self._bootstrap_url(kind)} --server-pin {pin} --state-dir {STATE_DIR}"
        )

    def _bootstrap_url(self, kind: str) -> str:
        """
        Return the bootstrap URL an agent of this kind should use.

        :param kind: ``local`` or ``remote``.
        :return: The bootstrap URL an agent of this kind should use.
        """
        if kind == "remote" and self.enrollment_public_url:
            return self.enrollment_public_url

        return self.enrollment_local_url


@dataclass(frozen=True, slots=True)
class EnrollmentTarget:
    """
    Bootstrap listener endpoints and its pinned server fingerprint.
    """

    endpoints: BootstrapEndpoints
    pin: str | None
