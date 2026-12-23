"""
The agent keeps the same HTTP status and JSON detail for typed operation errors.
"""

import httpx
import pytest
from fastapi import FastAPI

from virtbyte_agent.domain.operation_errors import (
    AgentOperationError,
    CaptureTooLargeError,
    HypervisorError,
    InvalidOperationError,
    OperationConflictError,
    ResourceMissingError,
    UnsupportedCaptureError,
    UploadValidationError,
)
from virtbyte_agent.errors import install_error_handlers


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ResourceMissingError, 404),
        (OperationConflictError, 409),
        (CaptureTooLargeError, 413),
        (UnsupportedCaptureError, 415),
        (InvalidOperationError, 422),
        (UploadValidationError, 422),
        (HypervisorError, 502),
    ],
)
async def test_operation_error_response(error: type[AgentOperationError], expected: int) -> None:
    app = FastAPI()
    install_error_handlers(app)

    @app.get("/operation")
    async def operation() -> None:
        raise error("operation failed")

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent") as client:
        response = await client.get("/operation")

    assert response.status_code == expected
    assert response.json() == {"detail": "operation failed"}
