"""
Host registration, certificate replacement/renewal, and held-task operator endpoints & CLI.
"""

import asyncio
import base64
import hashlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from compute_support import PROJECT, World, adopt_body, build_world, key
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from harness import LocalBackend
from sqlalchemy import update

from virtbyte_backend import cli
from virtbyte_backend.domain.compute import MAX_ATTEMPTS
from virtbyte_backend.integrations.agent import AgentError
from virtbyte_backend.main import create_bootstrap_app
from virtbyte_backend.models import DEFAULT_CLUSTER_ID, Node, OperationTask

type Json = dict[str, Any]
BASE = f"/api/v1/projects/{PROJECT}"


def _make_leaf(cn: str) -> tuple[ec.EllipticCurvePrivateKey, bytes, bytes, str, bytes]:
    """
    Generate an EC P-256 key, self-signed leaf cert, fingerprint, CSR PEM and CSR SHA-256 digest.

    :param cn: common name embedded in the subject.
    """
    private_key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(tz=UTC)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=30))
        .sign(private_key, hashes.SHA256())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    csr = x509.CertificateSigningRequestBuilder().subject_name(subject).sign(private_key, hashes.SHA256())
    csr_pem = csr.public_bytes(serialization.Encoding.PEM).decode("ascii")
    csr_sha256 = hashlib.sha256(csr.public_bytes(serialization.Encoding.DER)).digest()
    return private_key, cert_pem, cert.fingerprint(hashes.SHA256()), csr_pem, csr_sha256


@pytest.fixture
async def world(local: LocalBackend, tmp_path: Path) -> AsyncIterator[World]:
    built = await build_world(local, tmp_path)
    yield built
    built.journal.close()


async def test_register_and_replace_certificate_via_http(local: LocalBackend) -> None:
    _, cert1_pem, fp1, _, _ = _make_leaf("pre-1")
    _, _, fp2, _, _ = _make_leaf("pre-2")

    reg = await local.post(
        "/api/v1/nodes/register",
        {
            "cluster_id": str(DEFAULT_CLUSTER_ID),
            "name": "pre-kvm-1",
            "agent_endpoint": "https://10.0.1.10:8443",
            "certificate_pem": cert1_pem.decode("ascii"),
        },
    )
    assert reg.status_code == 201
    node = reg.json()
    node_id = node["summary"]["id"]
    assert node["summary"]["configuration_version"] == 0

    async with local.services.database.transaction() as session:
        stored = await session.get(Node, UUID(node_id))
    assert stored is not None
    assert stored.certificate_sha256 == fp1

    conflict = await local.post(
        f"/api/v1/nodes/{node_id}/certificate",
        {"expected_version": 99, "certificate_sha256": fp2.hex()},
    )
    assert conflict.status_code == 409

    rotated = await local.post(
        f"/api/v1/nodes/{node_id}/certificate",
        {"expected_version": 0, "certificate_sha256": f"sha256:{fp2.hex()}"},
    )
    assert rotated.status_code == 200
    assert rotated.json()["summary"]["configuration_version"] == 1

    async with local.services.database.transaction() as session:
        stored_after = await session.get(Node, UUID(node_id))
    assert stored_after is not None
    assert stored_after.certificate_sha256 == fp2


async def test_agent_certificate_self_renewal_verifies_possession_and_rotates_pin(local: LocalBackend) -> None:
    old_key, old_cert_pem, old_fp, _, _ = _make_leaf("renew-node")
    reg = await local.post(
        "/api/v1/nodes/register",
        {
            "cluster_id": str(DEFAULT_CLUSTER_ID),
            "name": "renew-kvm",
            "agent_endpoint": "https://10.0.2.20:8443",
            "certificate_pem": old_cert_pem.decode("ascii"),
        },
    )
    node_id = reg.json()["summary"]["id"]

    new_key, _, _, csr_pem, csr_sha256 = _make_leaf("renew-node")
    bad_proof = base64.b64encode(new_key.sign(csr_sha256, ec.ECDSA(hashes.SHA256()))).decode("ascii")
    valid_proof = base64.b64encode(old_key.sign(csr_sha256, ec.ECDSA(hashes.SHA256()))).decode("ascii")

    boot_app = create_bootstrap_app(local.services.settings, clock=local.clock)
    async with (
        boot_app.router.lifespan_context(boot_app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=boot_app), base_url="https://boot") as boot,
    ):
        refused = await boot.post(
            "/agent/v1/renew",
            json={
                "node_id": node_id,
                "current_cert_pem": old_cert_pem.decode("ascii"),
                "csr_pem": csr_pem,
                "proof_signature_b64": bad_proof,
            },
        )
        assert refused.status_code == 403

        renewed = await boot.post(
            "/agent/v1/renew",
            json={
                "node_id": node_id,
                "current_cert_pem": old_cert_pem.decode("ascii"),
                "csr_pem": csr_pem,
                "proof_signature_b64": valid_proof,
            },
        )

    assert renewed.status_code == 200
    body = renewed.json()
    new_cert = x509.load_pem_x509_certificate(body["certificate_chain_pem"].encode("ascii"))
    new_fp = new_cert.fingerprint(hashes.SHA256())
    assert new_fp != old_fp

    async with local.services.database.transaction() as session:
        stored = await session.get(Node, UUID(node_id))
    assert stored is not None
    assert stored.certificate_sha256 == new_fp


async def _make_held_task(world: World) -> str:
    await world.local.post(f"{BASE}/vms", adopt_body(world), key())
    await world.engine.run_once()
    vm = (await world.local.browser.get(f"{BASE}/vms")).json()["items"][0]

    accepted = (
        await world.local.post(
            f"{BASE}/vms/{vm['id']}/actions",
            {"operation": "start", "expected_generation": vm["generation"]},
            key(),
        )
    ).json()
    world.agents.scripted = [AgentError("down")] * MAX_ATTEMPTS
    async with world.local.services.database.transaction() as session:
        await session.execute(update(OperationTask).values(deadline=OperationTask.deadline + timedelta(days=1)))

    for _ in range(MAX_ATTEMPTS + 1):
        world.local.clock.advance(timedelta(seconds=61))
        await world.engine.run_once()
    task_id: str = accepted["task_id"]
    return task_id


async def test_held_task_operator_routes_and_cli(
    world: World,
    database_url: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task_id = await _make_held_task(world)

    held_page = (await world.local.browser.get("/api/v1/nodes/tasks/held")).json()
    assert [t["id"] for t in held_page["items"]] == [task_id]

    failed = await world.local.post(f"/api/v1/nodes/tasks/{task_id}/fail", {"reason": "domain deleted out of band"})
    assert failed.status_code == 200
    assert failed.json()["status"] == "FAILED"

    held_after = (await world.local.browser.get("/api/v1/nodes/tasks/held")).json()
    assert held_after["items"] == []

    _, cert_pem, _, _, _ = _make_leaf("cli-node")
    _, _, new_fp, _, _ = _make_leaf("cli-node-new")
    cert_path = tmp_path / "node.pem"
    cert_path.write_bytes(cert_pem)

    monkeypatch.setenv("VIRTBYTE_DATABASE_URL", database_url)
    assert (
        await asyncio.to_thread(
            cli.main,
            [
                "node",
                "register",
                str(DEFAULT_CLUSTER_ID),
                "cli-kvm",
                "https://10.0.9.9:8443",
                "--cert",
                str(cert_path),
            ],
        )
        == 0
    )
    out = capsys.readouterr().out
    registered_id = out.strip().split()[0]

    assert (
        await asyncio.to_thread(
            cli.main, ["node", "replace-certificate", registered_id, "--version", "0", "--pin", new_fp.hex()]
        )
        == 0
    )
    assert "certificate replaced" in capsys.readouterr().out
    assert await asyncio.to_thread(cli.main, ["tasks", "held"]) == 0
