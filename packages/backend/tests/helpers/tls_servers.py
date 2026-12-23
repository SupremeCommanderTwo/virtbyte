"""
Run uvicorn servers inside a test and shut them down cleanly.
"""

import asyncio
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI


@asynccontextmanager
async def serving(
    app: FastAPI, *, certificate: Path, key: Path, client_ca: Path | None = None, port: int = 0
) -> AsyncIterator[str]:
    """
    Serve ``app`` over TLS on loopback and yield its URL.

    :param app: the application to serve.
    :param certificate: the server certificate chain (PEM).
    :param key: the server's private key (PEM).
    :param client_ca: if given, clients must present a certificate it signed.
    :param port: the port to listen on; 0 picks a free one.
    """
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            lifespan="on",
            timeout_graceful_shutdown=5,
            ssl_certfile=str(certificate),
            ssl_keyfile=str(key),
            ssl_ca_certs=str(client_ca) if client_ca else None,
            ssl_cert_reqs=ssl.CERT_REQUIRED if client_ca else ssl.CERT_NONE,
        )
    )
    task = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(15):
            while not server.started:
                if task.done():
                    await task
                    raise RuntimeError("TLS test server stopped before startup")
                await asyncio.sleep(0.01)

        yield f"https://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    finally:
        server.should_exit = True
        await task


def free_port() -> int:
    """
    Return a TCP port that is free on loopback right now.
    """
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])
