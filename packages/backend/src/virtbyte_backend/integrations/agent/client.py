"""
Composed mTLS client of the host agent API.
"""

from virtbyte_backend.integrations.agent.command_rpc import CommandAgentMixin
from virtbyte_backend.integrations.agent.events_rpc import EventAgentMixin
from virtbyte_backend.integrations.agent.guest_rpc import GuestAgentMixin
from virtbyte_backend.integrations.agent.infra_rpc import InfraAgentMixin
from virtbyte_backend.integrations.agent.kms_rpc import KmsAgentMixin
from virtbyte_backend.integrations.agent.media_rpc import MediaAgentMixin
from virtbyte_backend.integrations.agent.volume_rpc import VolumeAgentMixin

__all__ = ["AgentClient"]


class AgentClient(
    InfraAgentMixin,
    VolumeAgentMixin,
    GuestAgentMixin,
    EventAgentMixin,
    KmsAgentMixin,
    MediaAgentMixin,
    CommandAgentMixin,
):
    """
    Full mTLS client of the host agent API.
    """
