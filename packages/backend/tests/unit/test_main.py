"""
The control plane application.
"""

import httpx

from virtbyte_backend.main import create_app
from virtbyte_backend.settings import BackendSettings


async def test_healthz_reports_ok(database_url: str) -> None:
    app = create_app(BackendSettings(database_url=database_url))
    transport = httpx.ASGITransport(app=app)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://localhost") as client,
    ):
        response = await client.get("/healthz")

    assert response.json() == {"status": "ok"}
