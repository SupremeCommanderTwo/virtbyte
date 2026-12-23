"""
Asynchronous command execution requests over pinned mTLS.
"""

from uuid import UUID

from virtbyte_backend.integrations.agent.base import (
    MAX_COMMAND_RESPONSE_BYTES,
    AgentAddress,
    AgentClientBase,
    RpcRequest,
    RpcResponse,
)
from virtbyte_contracts.agent import COMMAND_EXECUTIONS_PATH
from virtbyte_contracts.commands import CommandExecution, CommandRequest

__all__ = ["CommandAgentMixin"]


class CommandAgentMixin(AgentClientBase):
    """
    Asynchronous agent command submission and status retrieval.
    """

    async def submit_command(self, address: AgentAddress, request: CommandRequest) -> CommandExecution:
        """
        Submit a journaled command without waiting for its execution.

        :param address: Pinned agent origin.
        :param request: Immutable command intent.
        :return: Current execution or final answer.
        """
        return await self._request_model(
            address,
            RpcRequest("POST", COMMAND_EXECUTIONS_PATH, body=request.model_dump_json()),
            RpcResponse(CommandExecution, "command execution", max_bytes=MAX_COMMAND_RESPONSE_BYTES),
        )

    async def command_status(self, address: AgentAddress, command_id: UUID) -> CommandExecution:
        """
        Long-poll a command's execution without repeating the command.

        :param address: Pinned agent origin.
        :param command_id: Previously accepted command identity.
        :return: Current execution or final answer.
        """
        return await self._request_model(
            address,
            RpcRequest("GET", f"{COMMAND_EXECUTIONS_PATH}/{command_id}", params={"wait": "1"}),
            RpcResponse(CommandExecution, "command execution", max_bytes=MAX_COMMAND_RESPONSE_BYTES),
        )
