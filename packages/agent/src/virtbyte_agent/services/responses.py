"""
Shared agent command outcomes.
"""

from virtbyte_contracts.commands import CommandOutcome, CommandRequest, CommandResponse
from virtbyte_contracts.observation import VmRuntimeState

__all__ = ["done", "failed", "retryable"]


def retryable(request: CommandRequest, stage: str, message: str | None) -> CommandResponse:
    """
    Build a retryable answer.

    :param request: command answered.
    :param stage: short retry reason code.
    :param message: human explanation.
    :return: A retryable answer.
    """
    return CommandResponse(
        command_id=request.command_id,
        outcome=CommandOutcome.RETRYABLE,
        stage=stage,
        message=message[:256] if message is not None else None,
    )


def done(request: CommandRequest, stage: str, state: VmRuntimeState | None = None) -> CommandResponse:
    """
    Build a success answer.

    :param request: the command answered.
    :param stage: what happened, in a few words.
    :param state: the power state observed, where the command has one.
    :return: A success answer.
    """
    return CommandResponse(
        command_id=request.command_id, outcome=CommandOutcome.SUCCEEDED, stage=stage, observed_state=state
    )


def failed(request: CommandRequest, stage: str, message: str | None) -> CommandResponse:
    """
    Build a permanent refusal.

    :param request: the command answered.
    :param stage: what happened, in a few words.
    :param message: why.
    :return: A permanent refusal.
    """
    return CommandResponse(
        command_id=request.command_id,
        outcome=CommandOutcome.FAILED,
        stage=stage,
        message=message[:256] if message is not None else None,
    )
