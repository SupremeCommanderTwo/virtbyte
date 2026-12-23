"""
The process entry point: serve the browser API and the enrollment listener.
"""

import asyncio
import ssl

import uvicorn

from virtbyte_backend.main import create_app, create_bootstrap_app
from virtbyte_backend.observability.logs import configure_logging
from virtbyte_backend.settings import BackendSettings
from virtbyte_contracts.browser_media import MAX_MEDIA_CHUNK

__all__ = ["run"]


def run() -> None:
    """
    Serve the browser API and, if configured, the enrollment listener.
    """
    settings = BackendSettings()
    configure_logging(settings.log_level, settings.log_format)
    asyncio.run(_serve(settings))


async def _serve(settings: BackendSettings) -> None:
    """
    Run the browser server and the enrollment server side by side.

    :param settings: the validated configuration.
    """
    servers = [
        uvicorn.Server(
            uvicorn.Config(
                create_app(settings),
                host=settings.http_host,
                port=settings.http_port,
                log_config=None,
                proxy_headers=True,
                forwarded_allow_ips=settings.trusted_proxies,
                ws_max_size=MAX_MEDIA_CHUNK,
                ws_max_queue=settings.virtual_media_buffer_frames,
            )
        )
    ]
    if settings.enrollment_configured:
        servers.append(_enrollment_server(settings))

    await asyncio.gather(*(server.serve() for server in servers))


def _enrollment_server(settings: BackendSettings) -> uvicorn.Server:
    """
    Build the TLS server for agent enrollment.

    :param settings: the validated configuration; its enrollment files are set.
    :return: The TLS server for agent enrollment.
    """
    return uvicorn.Server(
        uvicorn.Config(
            create_bootstrap_app(settings),
            host=settings.enrollment_host,
            port=settings.enrollment_port,
            ssl_certfile=str(settings.enrollment_cert),
            ssl_keyfile=str(settings.enrollment_key),
            ssl_version=ssl.PROTOCOL_TLS_SERVER,
        )
    )
