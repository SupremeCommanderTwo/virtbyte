"""
Agent certificate self-renewal service and ``virtbyte-agent renew`` CLI.
"""

import asyncio
import json
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi import FastAPI, Request

from virtbyte_agent import cli
from virtbyte_agent.security.state import CERTIFICATE_FILE, KEY_FILE, MANIFEST_FILE, StateError, write_private
from virtbyte_agent.services.enrollment import renew


def _tls_pair(tmp_path: Path, cn: str) -> tuple[Path, Path, str]:
    """
    Create a self-signed TLS cert/key file pair and its ``sha256:<hex>`` pin.

    :param tmp_path: directory to hold temporary PEM files.
    :param cn: subject common name.
    """
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(tz=UTC)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=30))
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / f"{cn}.crt"
    key_path = tmp_path / f"{cn}.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return cert_path, key_path, f"sha256:{cert.fingerprint(hashes.SHA256()).hex()}"


def _seed_enrolled_state(state_dir: Path) -> tuple[str, bytes]:
    """
    Populate a valid private agent state directory with an enrolled manifest and keypair.

    :param state_dir: agent state directory.
    :return: ``(node_id, original_key_pem)``.
    """
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(tz=UTC)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "agent-old")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=30))
        .sign(key, hashes.SHA256())
    )
    node_id = str(uuid4())
    key_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_private(state_dir / KEY_FILE, key_pem)
    write_private(state_dir / CERTIFICATE_FILE, cert.public_bytes(serialization.Encoding.PEM))
    write_private(
        state_dir / MANIFEST_FILE,
        json.dumps(
            {
                "node_id": node_id,
                "cluster_id": str(uuid4()),
                "agent_endpoint": "https://127.0.0.1:8443",
            }
        ).encode("utf-8"),
    )
    return node_id, key_pem


@asynccontextmanager
async def _mock_bootstrap(tmp_path: Path) -> AsyncIterator[tuple[str, str, list[dict[str, object]]]]:
    tls_cert, tls_key, server_pin = _tls_pair(tmp_path, "bootstrap")
    ca_cert_path, ca_key_path, _ = _tls_pair(tmp_path, "ca")
    ca_cert = x509.load_pem_x509_certificate(ca_cert_path.read_bytes())
    ca_key = serialization.load_pem_private_key(ca_key_path.read_bytes(), password=None)
    assert isinstance(ca_key, ec.EllipticCurvePrivateKey)
    seen: list[dict[str, object]] = []
    app = FastAPI()

    @app.post("/agent/v1/renew")
    async def handle_renew(request: Request) -> dict[str, object]:
        body: dict[str, object] = await request.json()
        seen.append(body)
        csr = x509.load_pem_x509_csr(str(body["csr_pem"]).encode("ascii"))
        now = datetime.now(tz=UTC)
        leaf = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"renewed-{len(seen)}")]))
            .issuer_name(ca_cert.subject)
            .public_key(csr.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=30))
            .sign(ca_key, hashes.SHA256())
        )
        chain_pem = leaf.public_bytes(serialization.Encoding.PEM) + ca_cert_path.read_bytes()
        return {
            "node_id": body["node_id"],
            "cluster_id": str(uuid4()),
            "agent_endpoint": "https://127.0.0.1:8443",
            "certificate_chain_pem": chain_pem.decode("ascii"),
            "client_ca_pem": ca_cert_path.read_text(encoding="ascii"),
        }

    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=0,
        log_level="warning",
        ssl_certfile=str(tls_cert),
        ssl_keyfile=str(tls_key),
        ssl_cert_reqs=ssl.CERT_NONE,
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)

    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"https://127.0.0.1:{port}", server_pin, seen
    finally:
        server.should_exit = True
        await task


async def test_agent_renew_preserves_and_rotates_key_over_pinned_tls(tmp_path: Path) -> None:
    state_dir = tmp_path / "agent-state"
    node_id, original_key = _seed_enrolled_state(state_dir)

    async with _mock_bootstrap(tmp_path) as (endpoint, server_pin, seen):
        await asyncio.to_thread(
            renew,
            endpoint=endpoint,
            pin=server_pin,
            state_dir=state_dir,
            rotate_key=False,
        )
        assert (state_dir / KEY_FILE).read_bytes() == original_key

        status = await asyncio.to_thread(
            cli.main,
            [
                "renew",
                "--endpoint",
                endpoint,
                "--server-pin",
                server_pin,
                "--state-dir",
                str(state_dir),
                "--rotate-key",
            ],
        )

    assert status == 0
    assert len(seen) == 2
    assert seen[0]["node_id"] == node_id
    assert (state_dir / KEY_FILE).read_bytes() != original_key
    assert (state_dir / CERTIFICATE_FILE).exists()

    un_enrolled = tmp_path / "empty-state"
    un_enrolled.mkdir(mode=0o700)
    with pytest.raises(StateError, match="not enrolled"):
        renew(state_dir=un_enrolled, endpoint="https://127.0.0.1:1", pin="sha256:" + "00" * 32)
