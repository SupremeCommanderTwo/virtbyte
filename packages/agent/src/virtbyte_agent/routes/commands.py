"""
``POST /v1/commands``: run one lifecycle command; the journal makes a repeat safe.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status

from virtbyte_agent.dependencies import require_executor
from virtbyte_agent.services.commands import NO_STATUS_WAIT, CommandExecutor
from virtbyte_contracts.agent import COMMAND_EXECUTIONS_PATH, COMMANDS_PATH
from virtbyte_contracts.commands import CommandExecution, CommandRequest, CommandResponse

__all__ = ["router"]

router = APIRouter()


@router.post(COMMANDS_PATH, response_model=CommandResponse)
async def run_command(
    command: CommandRequest, executor: Annotated[CommandExecutor, Depends(require_executor)]
) -> CommandResponse:
    """
    Execute one lifecycle command.

    :param command: what to do, to which guest.
    :param executor: the command executor.
    :return: The command outcome and any failure reason.
    """
    return await executor.execute(command)


@router.post(COMMAND_EXECUTIONS_PATH, response_model=CommandExecution, status_code=status.HTTP_202_ACCEPTED)
async def submit_command(
    command: CommandRequest, executor: Annotated[CommandExecutor, Depends(require_executor)]
) -> CommandExecution:
    """
    Accept a durable lifecycle command without waiting for execution.

    :param command: Immutable command intent.
    :param executor: Agent command executor.
    :return: Execution progress or completed result.
    """
    return await executor.submit(command)


@router.get(COMMAND_EXECUTIONS_PATH + "/{command_id}", response_model=CommandExecution)
async def command_status(
    command_id: UUID,
    executor: Annotated[CommandExecutor, Depends(require_executor)],
    wait: Annotated[float, Query(ge=0, le=5)] = NO_STATUS_WAIT,
) -> CommandExecution:
    """
    Recover a command's execution state without repeating its side effects.

    :param command_id: Command identity.
    :param executor: Agent command executor.
    :param wait: Optional bounded long-poll duration.
    :raises HTTPException: If the command execution is unknown.
    :return: Execution progress or completed result.
    """
    execution = await executor.status(command_id, wait)
    if execution is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "command execution is unknown")

    return execution
