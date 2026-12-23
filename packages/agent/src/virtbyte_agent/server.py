"""
Serve the agent over mutual TLS with the identity enrollment wrote, or files the operator configured.
"""

import ssl
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from libvirtpy.client import AsyncLibvirtClient

from virtbyte_agent.lifespan import (
    AgentComponents,
    browser_media_factory,
    console_factory,
    executor_factory,
    guest_device_factory,
    host_lifecycle_factory,
    network_factory,
    ova_factory,
    storage_factory,
)
from virtbyte_agent.main import create_app
from virtbyte_agent.security.state import load_identity
from virtbyte_agent.settings import AgentSettings
from virtbyte_contracts import VirtbyteError
from virtbyte_contracts.browser_media import MAX_MEDIA_CHUNK

__all__ = ["build_app", "run"]


def run() -> None:
    """
    Serve the agent over mutual TLS until the process is stopped.

    :raises SystemExit: if no complete TLS identity is configured.
    """
    settings = AgentSettings()
    certificate, key, client_ca = _tls_files(settings)
    uvicorn.run(
        build_app(settings),
        host=settings.host,
        port=settings.port,
        ssl_certfile=certificate,
        ssl_keyfile=key,
        ssl_ca_certs=str(client_ca),
        ssl_cert_reqs=ssl.CERT_REQUIRED,
        ws_max_size=MAX_MEDIA_CHUNK,
        ws_max_queue=settings.browser_iso_buffer_frames,
        timeout_keep_alive=settings.http_keep_alive_seconds,
    )


def build_app(settings: AgentSettings) -> FastAPI:
    """
    Build the agent application connected to the configured libvirt daemon.

    :param settings: where the libvirt daemon is.
    :return: the application.
    """

    async def open_connection() -> AsyncLibvirtClient:
        """
        Connect to the daemon, reconnecting if the connection drops.
        """
        return await AsyncLibvirtClient.open(settings.libvirt_uri, reconnect=True)

    return create_app(
        open_connection,
        AgentComponents(
            executor_factory=executor_factory(settings),
            monitor_factory=open_connection,
            console_factory=console_factory(settings),
            browser_media_factory=browser_media_factory(settings),
            network_factory=network_factory(settings),
            storage_factory=storage_factory(settings),
            ova_store=ova_factory(settings),
            host_lifecycle_factory=host_lifecycle_factory(settings),
            guest_device_factory=guest_device_factory(settings),
        ),
    )


def _tls_files(settings: AgentSettings) -> tuple[Path, Path, Path]:
    """
    Return the certificate, key and client CA to serve with.

    :param settings: the agent configuration.
    :raises SystemExit: if the identity is missing, partial or mixed.
    :return: The certificate, key and client CA to serve with.
    """
    manual = (settings.tls_cert, settings.tls_key, settings.tls_client_ca)
    if settings.state_dir is not None:
        return _enrolled_files(settings.state_dir, mixed=any(manual))
    if settings.tls_cert and settings.tls_key and settings.tls_client_ca:
        return settings.tls_cert, settings.tls_key, settings.tls_client_ca
    raise SystemExit(
        "mTLS is mandatory: set VIRTBYTE_AGENT_STATE_DIR (after `enroll`) or VIRTBYTE_AGENT_TLS_CERT/KEY/CLIENT_CA"
    )


def _enrolled_files(state_dir: Path, *, mixed: bool) -> tuple[Path, Path, Path]:
    """
    Return the files of an enrolled identity.

    :param state_dir: the state directory written by ``enroll``.
    :param mixed: whether manual TLS files are also configured.
    :raises SystemExit: if mixed, or the directory holds no completed enrollment.
    :return: The files of an enrolled identity.
    """
    if mixed:
        raise SystemExit("do not combine VIRTBYTE_AGENT_STATE_DIR with manual TLS files")
    try:
        identity = load_identity(state_dir)
    except VirtbyteError as error:
        raise SystemExit(str(error)) from error
    if identity is None:
        raise SystemExit(f"{state_dir} holds no completed enrollment; run `enroll`")
    return identity.certificate, identity.key, identity.client_ca
