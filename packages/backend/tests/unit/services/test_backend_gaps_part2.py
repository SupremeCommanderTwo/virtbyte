"""
Unit tests closing coverage gaps in agent transport, issuer, runtime settings, settlement, and core coordinators.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpcore
import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from sqlalchemy.exc import SQLAlchemyError

from virtbyte_backend.db import Database
from virtbyte_backend.domain.freshness import FreshnessPolicy
from virtbyte_backend.domain.operation_context import OperationContext
from virtbyte_backend.domain.principals import Principal
from virtbyte_backend.domain.resource_access import ResourcePermission, ResourceRef
from virtbyte_backend.domain.storage_transfer import PoolDestination, ResourceAttribution, UploadStream
from virtbyte_backend.errors import (
    DiskNotFoundError,
    InvalidRequestError,
    NodeUnavailableError,
    OvaExportNotFoundError,
    PlacementRefusedError,
    ProjectForbiddenError,
    ProjectNotFoundError,
    VmStateError,
)
from virtbyte_backend.integrations.agent import AgentClient, AgentError
from virtbyte_backend.integrations.agent.base import AgentAddress
from virtbyte_backend.integrations.agent.transport import (
    _PinnedStream,
    check_stream_status,
    error_summary,
    file_chunks,
    verify_channel,
)
from virtbyte_backend.integrations.image_store import ImageStore
from virtbyte_backend.models import (
    BackupSchedule,
    Cluster,
    ImageVersion,
    IsoImage,
    ManagedVm,
    Node,
    OvaExport,
    Project,
    StoragePool,
    VirtualDisk,
    VmBackup,
    VmSnapshot,
)
from virtbyte_backend.repositories.nodes import NodeRepository
from virtbyte_backend.repositories.resilience import ResilienceRepository
from virtbyte_backend.repositories.storage import StorageRepository
from virtbyte_backend.repositories.vms import ManagedVmRepository
from virtbyte_backend.runtime_settings import open_image_store_for_config, restore_db_image_store
from virtbyte_backend.schemas.online_ops import HotPlugCpuMemRequest, HotPlugDiskDetachRequest
from virtbyte_backend.schemas.resilience import (
    FaultToleranceEnableRequest,
    FaultToleranceFailoverRequest,
    LiveMigrateRequest,
)
from virtbyte_backend.security.issuer import IssuerError, NodeIssuer, verify_possession_signature
from virtbyte_backend.services.admission import Admission
from virtbyte_backend.services.compute import ComputeService
from virtbyte_backend.services.images.pool_media import ImagePoolLimits, PoolMediaCoordinator
from virtbyte_backend.services.management import ManagementService
from virtbyte_backend.services.online_ops.hot_plug import HotPlugCoordinator
from virtbyte_backend.services.projects import ProjectService
from virtbyte_backend.services.provisioning import ProvisioningService
from virtbyte_backend.services.provisioning.placement import PlacementPolicy
from virtbyte_backend.services.resilience.fault_tolerance import FaultToleranceCoordinator
from virtbyte_backend.services.resilience.migration import LiveMigrationCoordinator, _resolve_target_uri
from virtbyte_backend.services.settlement.context import SettlementOutcome, SettlementRepos
from virtbyte_backend.services.settlement.storage_rules import (
    backup_created,
    backup_deleted,
    backup_restored,
    disk_moved,
    disk_resized,
    ova_exported,
    reverted,
    snapshot_deleted,
)
from virtbyte_backend.services.storage_ops.ova import OvaCoordinator
from virtbyte_backend.services.storage_ops.port import StorageSupport
from virtbyte_backend.settings import BackendSettings
from virtbyte_contracts.agent import (
    CAPABILITY_FAULT_TOLERANCE,
    CAPABILITY_LIVE_MIGRATION,
    CAPABILITY_ONLINE_OPS,
    CAPABILITY_STORAGE_ADMIN,
    CAPABILITY_VM_ACTIONS,
)
from virtbyte_contracts.browser_media import MediaGrant
from virtbyte_contracts.commands import CommandOutcome, CommandResponse


def _now() -> datetime:
    return datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


async def test_transport_volume_rpc_issuer_and_runtime_settings(tmp_path: Path) -> None:
    # file_chunks + verify_channel + check_stream_status + error_summary
    f = tmp_path / "chunked.bin"
    f.write_bytes(b"hello-world")
    assert b"".join([c async for c in file_chunks(f)]) == b"hello-world"

    grant = MediaGrant(
        session_id=uuid4(),
        project_id=uuid4(),
        vm_id=uuid4(),
        node_id=uuid4(),
        libvirt_uuid=uuid4(),
        generation=1,
        size_bytes=512,
        expires_unix_ms=9999999999999,
    )
    bad_ssl = SimpleNamespace(getpeercert=lambda binary_form=True: b"wrong")  # noqa: ARG005
    chan = SimpleNamespace(
        transport=SimpleNamespace(get_extra_info=lambda _k: bad_ssl),
        send=AsyncMock(),
        recv=AsyncMock(return_value='{"ok": false, "error": "nope"}'),
    )
    with pytest.raises(AgentError, match="does not match its pin"):
        await verify_channel(chan, b"a" * 32, grant)  # type: ignore[arg-type]

    good_pin = hashlib.sha256(b"wrong").digest()
    with pytest.raises(AgentError, match="nope"):
        await verify_channel(chan, good_pin, grant)  # type: ignore[arg-type]

    chan.recv = AsyncMock(return_value="{bad-json")
    with pytest.raises(AgentError, match="valid console answer"):
        await verify_channel(chan, good_pin, grant)  # type: ignore[arg-type]

    req = httpx.Request("GET", "https://agent:8443/v1/test")
    with pytest.raises(httpx.HTTPStatusError):
        await check_stream_status(httpx.Response(404, json={"detail": "not found"}, request=req))

    oversized = b"x" * (65 * 1024)
    with pytest.raises(httpx.HTTPStatusError):
        await check_stream_status(httpx.Response(404, content=oversized, request=req))

    assert "bad req" in error_summary(
        httpx.HTTPStatusError(
            "400", request=req, response=httpx.Response(400, json={"detail": "bad   req"}, request=req)
        )
    )
    assert "HTTP 502" in error_summary(
        httpx.HTTPStatusError("502", request=req, response=httpx.Response(502, request=req))
    )
    assert "in time" in error_summary(httpx.TimeoutException("timeout"))
    assert "does not match its pin" in error_summary(httpx.ConnectError("agent certificate does not match its pin"))
    assert "secure connection" in error_summary(httpx.ConnectError("refused"))
    assert "failed" in error_summary(httpx.HTTPError("other"))

    # _PinnedStream.start_tls pin mismatch closes inner and raises ConnectError
    secured_inner = SimpleNamespace(get_extra_info=lambda _k: bad_ssl, aclose=AsyncMock())
    raw_inner: Any = SimpleNamespace(start_tls=AsyncMock(return_value=secured_inner), get_extra_info=lambda _k: None)
    ps = _PinnedStream(raw_inner, b"z" * 32)
    with pytest.raises(httpcore.ConnectError, match="does not match"):
        await ps.start_tls(None)  # type: ignore[arg-type]
    secured_inner.aclose.assert_awaited()

    # volume_rpc: upload_pool_volume_content + import_ova_to_pool error paths
    ac = MagicMock(spec=AgentClient)
    http_client = AsyncMock()
    ac._client = AsyncMock(return_value=http_client)
    ac._timeouts = MagicMock(return_value=10.0)
    http_client.put.return_value = httpx.Response(200, content=b"{invalid", request=req)
    http_client.post.return_value = httpx.Response(500, request=req)

    async def _one() -> AsyncIterator[bytes]:
        yield b"x"

    from virtbyte_contracts.storage import VolumeUploadSpec

    with pytest.raises(AgentError, match="invalid response"):
        await AgentClient.upload_pool_volume_content(
            ac,
            AgentAddress("https://agent:8443", b"a" * 32),
            VolumeUploadSpec(uuid4(), "v.iso", 1, fmt="raw", expected_sha256="a" * 64, validate_image=False),
            _one(),
        )
    with pytest.raises(AgentError, match="OVA import failed"):
        await AgentClient.import_ova_to_pool(
            ac,
            AgentAddress("https://agent:8443", b"a" * 32),
            pool_uuid=uuid4(),
            stream=UploadStream(_one(), 1),
            volume_name="disk.qcow2",
        )
    http_client.post.return_value = httpx.Response(200, content=b"{bad", request=req)
    with pytest.raises(AgentError, match="invalid response"):
        await AgentClient.import_ova_to_pool(
            ac,
            AgentAddress("https://agent:8443", b"a" * 32),
            pool_uuid=uuid4(),
            stream=UploadStream(_one(), 1),
        )

    # verify_possession_signature + NodeIssuer.load error branches
    now = dt.datetime.now(dt.UTC)
    ed_priv = ed25519.Ed25519PrivateKey.generate()
    ed_cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ed")]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ed")]))
        .public_key(ed_priv.public_key())
        .serial_number(1)
        .not_valid_before(now - timedelta(hours=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(ed_priv, None)
    )
    ed_pem = ed_cert.public_bytes(serialization.Encoding.PEM).decode()
    ed_pin = ed_cert.fingerprint(hashes.SHA256())
    sig_ed = base64.b64encode(ed_priv.sign(b"hello")).decode()
    assert verify_possession_signature(cert_pem=ed_pem, expected_pin=ed_pin, payload=b"hello", signature_b64=sig_ed)
    assert not verify_possession_signature(
        cert_pem=ed_pem, expected_pin=b"0" * 32, payload=b"hello", signature_b64=sig_ed
    )
    assert not verify_possession_signature(
        cert_pem=ed_pem, expected_pin=ed_pin, payload=b"hello", signature_b64=base64.b64encode(b"bad" * 20).decode()
    )

    ec_priv = ec.generate_private_key(ec.SECP256R1())
    ec_cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ec")]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "ec")]))
        .public_key(ec_priv.public_key())
        .serial_number(2)
        .not_valid_before(now - timedelta(hours=1))
        .not_valid_after(now + timedelta(days=1))
        .sign(ec_priv, hashes.SHA256())
    )
    ec_pem = ec_cert.public_bytes(serialization.Encoding.PEM).decode()
    ec_pin = ec_cert.fingerprint(hashes.SHA256())
    sig_ec = base64.b64encode(ec_priv.sign(b"hello", ec.ECDSA(hashes.SHA256()))).decode()
    assert verify_possession_signature(cert_pem=ec_pem, expected_pin=ec_pin, payload=b"hello", signature_b64=sig_ec)

    # NodeIssuer.load rejections (RSA unsupported, mismatched key, missing/invalid extensions)
    rsa_priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    rsa_cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "rsa")]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "root-ca")]))
        .public_key(rsa_priv.public_key())
        .serial_number(3)
        .not_valid_before(now - timedelta(hours=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(rsa_priv.public_key()), critical=False)
        .sign(rsa_priv, hashes.SHA256())
    )
    rsa_c_p, rsa_k_p = tmp_path / "rsa.crt", tmp_path / "rsa.key"
    rsa_c_p.write_bytes(rsa_cert.public_bytes(serialization.Encoding.PEM))
    rsa_k_p.write_bytes(
        rsa_priv.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    with pytest.raises(IssuerError, match="not supported"):
        NodeIssuer.load(rsa_c_p, rsa_k_p, now=now)

    # Bad EKU / KeyUsage / pathlen on EC issuer
    bad_ca = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "badca")]))
        .issuer_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "root-ca")]))
        .public_key(ec_priv.public_key())
        .serial_number(4)
        .not_valid_before(now - timedelta(hours=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=1), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ec_priv.public_key()), critical=False)
        .sign(ec_priv, hashes.SHA256())
    )
    bad_c_p, ec_k_p = tmp_path / "bad.crt", tmp_path / "ec.key"
    bad_c_p.write_bytes(bad_ca.public_bytes(serialization.Encoding.PEM))
    ec_k_p.write_bytes(
        ec_priv.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    with pytest.raises(IssuerError, match="pathlen:0"):
        NodeIssuer.load(bad_c_p, ec_k_p, now=now)

    # runtime_settings: open_image_store_for_config PermissionError & restore_db_image_store guards
    if os.geteuid() != 0:
        ro_parent = tmp_path / "ro"
        ro_parent.mkdir(mode=0o500)
        try:
            with pytest.raises(InvalidRequestError, match="Permission denied"):
                open_image_store_for_config(str(ro_parent / "sub"))
        finally:
            ro_parent.chmod(0o700)

    good_dir = tmp_path / "img_ok"
    good_dir.mkdir(mode=0o700)
    settings_db: Any = SimpleNamespace(transaction=MagicMock(side_effect=SQLAlchemyError("db unavailable")))
    st: Any = SimpleNamespace(image_store=object(), database=settings_db, engine=None, image_worker=None)
    await restore_db_image_store(
        st, BackendSettings(database_url="postgresql+asyncpg://u@h/db"), lambda: now, workers=False
    )
    st.image_store = None
    await restore_db_image_store(
        st, BackendSettings(database_url="postgresql+asyncpg://u@h/db"), lambda: now, workers=False
    )


async def test_settlement_storage_rules_and_services_gaps(database_url: str, tmp_path: Path) -> None:
    db = Database(database_url)
    now = _now()
    clock = lambda: now  # noqa: E731
    policy = FreshnessPolicy(timedelta(minutes=5), timedelta(minutes=5))
    cluster_id, node_id, node2_id, project_id, vm_id = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
    pool_id, target_pool_id = uuid4(), uuid4()

    try:
        async with db.transaction() as session:
            session.add(Cluster(id=cluster_id, name="cl-s2"))
            await session.flush()
            session.add_all(
                [
                    Node(
                        id=node_id,
                        cluster_id=cluster_id,
                        name="n1",
                        endpoint="https://10.0.0.1:8443",
                        certificate_sha256=b"a" * 32,
                        capabilities=[
                            CAPABILITY_VM_ACTIONS,
                            CAPABILITY_LIVE_MIGRATION,
                            CAPABILITY_ONLINE_OPS,
                            CAPABILITY_FAULT_TOLERANCE,
                            CAPABILITY_STORAGE_ADMIN,
                        ],
                        last_seen_at=now,
                        hypervisor_received_at=now,
                    ),
                    Node(
                        id=node2_id,
                        cluster_id=cluster_id,
                        name="n2",
                        endpoint="https://10.0.0.2:8443",
                        certificate_sha256=b"b" * 32,
                        capabilities=[
                            CAPABILITY_VM_ACTIONS,
                            CAPABILITY_LIVE_MIGRATION,
                            CAPABILITY_FAULT_TOLERANCE,
                            CAPABILITY_STORAGE_ADMIN,
                        ],
                        maintenance=True,
                        maintenance_reason="draining",
                        last_seen_at=now,
                        hypervisor_received_at=now,
                    ),
                ]
            )
            session.add(Project(id=project_id, name="proj-s2"))
            await session.flush()
            p1 = StoragePool(
                id=pool_id,
                node_id=node_id,
                pool_uuid=uuid4(),
                name="p1",
                type="dir",
                state="RUNNING",
                capacity_bytes=100 << 30,
                allocation_bytes=10 << 30,
                available_bytes=90 << 30,
                first_seen_at=now,
            )
            p2 = StoragePool(
                id=target_pool_id,
                node_id=node_id,
                pool_uuid=uuid4(),
                name="p2",
                type="dir",
                state="RUNNING",
                capacity_bytes=100 << 30,
                allocation_bytes=10 << 30,
                available_bytes=90 << 30,
                first_seen_at=now,
            )
            session.add_all([p1, p2])
            await session.flush()
            vm = ManagedVm(
                id=vm_id,
                project_id=project_id,
                node_id=node_id,
                libvirt_uuid=uuid4(),
                name="vm-s2",
                origin="provisioned",
                vcpus=1,
                memory_bytes=512 << 20,
                generation=1,
                adopted=True,
            )
            session.add(vm)
            await session.flush()
            root_disk = VirtualDisk(
                id=uuid4(),
                project_id=project_id,
                vm_id=vm_id,
                origin_vm_id=vm_id,
                pool_id=pool_id,
                role="root",
                slot=0,
                volume_name=f"virtbyte-{vm_id}-root.qcow2",
                capacity_bytes=10 << 30,
                state="READY",
            )
            session.add(root_disk)

        # Settlement rules: snapshot_deleted, reverted, backup_*, disk_moved, ova_exported, disk_resized
        async with db.transaction() as session:
            settled_vm = await session.get(ManagedVm, vm_id)
            assert settled_vm is not None
            snap_id = uuid4()
            snap = VmSnapshot(
                id=snap_id,
                project_id=project_id,
                vm_id=vm_id,
                name="s1",
                state="CREATING",
                is_current=True,
                config={"vcpus": 2, "memory_mib": 1024, "hardware": {}},
            )
            bsched = BackupSchedule(
                project_id=project_id,
                vm_id=vm_id,
                name="hourly",
                cron_expr="0 * * * *",
                retention_count=1,
                next_run_at=now,
            )
            session.add(snap)
            session.add(bsched)
            await session.flush()

            b1 = VmBackup(
                project_id=project_id, vm_id=vm_id, node_id=node_id, schedule_id=bsched.id, name="b1", state="QUEUED"
            )
            b2 = VmBackup(
                project_id=project_id,
                vm_id=vm_id,
                node_id=node_id,
                schedule_id=bsched.id,
                name="b2",
                state="READY",
                completed_at=now - timedelta(hours=1),
            )
            ova = OvaExport(
                project_id=project_id, vm_id=vm_id, node_id=node_id, name="ova1", filename="ova1.ova", state="QUEUED"
            )
            session.add_all([b1, b2, ova])
            await session.flush()

            repos = SettlementRepos(session)
            ok_out = SettlementOutcome(
                succeeded=True,
                now=now,
                response=CommandResponse(
                    command_id=uuid4(),
                    outcome=CommandOutcome.SUCCEEDED,
                    stage="done",
                    backup_bytes=123,
                    backup_checksums={"root": "aa"},
                    ova_bytes=456,
                    ova_sha256="b" * 64,
                ),
            )
            fail_out = SettlementOutcome(succeeded=False, now=now, response=None)

            task_snap = SimpleNamespace(command={"snapshot": {"snapshot_id": str(snap_id)}}, last_error="snap err")
            await reverted(repos, settled_vm, task_snap, ok_out)  # type: ignore[arg-type]
            assert settled_vm.vcpus == 2 and settled_vm.memory_bytes == (1024 << 20)
            await snapshot_deleted(repos, settled_vm, task_snap, fail_out)  # type: ignore[arg-type]
            assert snap.error == "snap err"
            await snapshot_deleted(repos, settled_vm, task_snap, ok_out)  # type: ignore[arg-type]

            task_bak = SimpleNamespace(command={"backup": {"backup_id": str(b1.id)}}, last_error="bak err")
            await backup_created(repos, task_bak, fail_out)  # type: ignore[arg-type]
            assert b1.state == "FAILED"
            await backup_created(repos, task_bak, ok_out)  # type: ignore[arg-type]
            assert b1.state == "READY"
            await backup_restored(repos, settled_vm, task_bak, fail_out)  # type: ignore[arg-type]
            await backup_deleted(repos, settled_vm, task_bak, fail_out)  # type: ignore[arg-type]
            await backup_deleted(repos, settled_vm, task_bak, ok_out)  # type: ignore[arg-type]

            task_ova = SimpleNamespace(command={"ova_export": {"export_id": str(ova.id)}}, last_error="ova err")
            await ova_exported(repos, task_ova, fail_out)  # type: ignore[arg-type]
            assert ova.state == "FAILED"
            await ova_exported(repos, task_ova, ok_out)  # type: ignore[arg-type]
            assert ova.state == "READY" and ova.size_bytes == 456

            task_mv = SimpleNamespace(
                command={
                    "disk_move": {
                        "disk_id": str(root_disk.id),
                        "volume_name": root_disk.volume_name,
                        "source_pool_uuid": str(p1.pool_uuid),
                        "target_pool_uuid": str(p2.pool_uuid),
                        "capacity_bytes": 10 << 30,
                        "configure": {
                            "vcpus": 1,
                            "memory_mib": 512,
                            "hardware": {},
                            "storage_pool_uuid": str(p1.pool_uuid),
                            "data_disk_count": 0,
                            "has_seed": False,
                        },
                    }
                }
            )
            await disk_moved(repos, settled_vm, task_mv, ok_out)  # type: ignore[arg-type]
            reloaded_disk = await session.get(VirtualDisk, root_disk.id)
            assert reloaded_disk is not None and reloaded_disk.pool_id == target_pool_id

            task_rs = SimpleNamespace(
                command={
                    "disk_resize": {
                        "volume_name": root_disk.volume_name,
                        "target_dev": "vda",
                        "new_capacity_bytes": 20 << 30,
                        "storage_pool_uuid": str(p2.pool_uuid),
                    }
                }
            )
            await disk_resized(repos, settled_vm, task_rs, ok_out)  # type: ignore[arg-type]
            assert reloaded_disk.capacity_bytes == 20 << 30

        # Migration, HotPlug, OVA, PoolMedia, Layout, FaultTolerance, ProjectService gaps
        async with db.transaction() as session:
            adm = Admission(session, policy, clock)
            adm.guest_state = AsyncMock(return_value="stopped")  # type: ignore[method-assign]
            mig = LiveMigrationCoordinator(session, adm, None, ResilienceRepository(session))
            mig_vm = await session.get(ManagedVm, vm_id)
            assert mig_vm is not None
            # Same node refusal
            with pytest.raises(PlacementRefusedError, match="must differ"):
                await mig._validate_live_migration(
                    mig_vm, LiveMigrateRequest(target_node_id=node_id, expected_generation=1)
                )
            # Maintenance target refusal
            with pytest.raises(PlacementRefusedError, match="maintenance"):
                await mig._validate_live_migration(
                    mig_vm, LiveMigrateRequest(target_node_id=node2_id, expected_generation=1)
                )

            assert (
                _resolve_target_uri("qemu:///system", "https://10.0.0.2:8443", encrypted=False)
                == "qemu+tcp://10.0.0.2/system"
            )
            assert (
                _resolve_target_uri("qemu+tls://host/system", "https://10.0.0.2:8443", encrypted=True)
                == "qemu+tls://host/system"
            )

            # HotPlug gaps
            comp = ComputeService(session, adm, policy, clock)
            prov = ProvisioningService(session, adm, PlacementPolicy(policy, require_kvm=False), clock)
            hp = HotPlugCoordinator(adm, prov, ManagedVmRepository(session), StorageRepository(session))
            ctx = OperationContext(actor="op", request_id="r", key=uuid4().hex)
            with pytest.raises(VmStateError, match="running"):
                await hp.hot_plug_cpu_mem(
                    project_id, vm_id, HotPlugCpuMemRequest(vcpus=2, expected_generation=1), context=ctx
                )
            with pytest.raises(DiskNotFoundError):
                await hp.detach_disk(
                    project_id, vm_id, HotPlugDiskDetachRequest(disk_id=uuid4(), expected_generation=1), context=ctx
                )

            # PoolMedia gaps
            pm = PoolMediaCoordinator(session, agents=None)
            with pytest.raises(NodeUnavailableError):
                await pm.pull_image(
                    project_id,
                    SimpleNamespace(
                        node_id=node_id,
                        pool_uuid=uuid4(),
                        name="img",
                        source_url="https://ex.com/a.img",
                        volume_name="a.img",
                        expected_sha256=None,
                        expected_bytes=10,
                    ),  # type: ignore[arg-type]
                    ResourceAttribution(actor="op", owner_user_id=None),
                    ImagePoolLimits(max_versions=5, max_reserved_bytes=100),
                )
            with pytest.raises(ProjectNotFoundError):
                await pm.import_ova(
                    uuid4(),
                    PoolDestination(node_id=node_id, pool_uuid=uuid4()),
                    UploadStream(file_chunks(Path("/dev/null")), 0),
                )

            img_no_node = ImageVersion(
                project_id=project_id,
                name="nn",
                source_sha256="a" * 64,
                source_bytes=10,
                state="READY",
                pool_uuid=uuid4(),
                volume_name="a.qcow2",
            )
            with pytest.raises(InvalidRequestError, match="missing node_id"):
                await pm.delete_image(img_no_node)

            # ManagementLayout gaps: iso_source non-READY & READY
            mgmt = ManagementService(session, adm, comp, prov, clock)
            layout_svc = mgmt._layout
            iso = IsoImage(project_id=project_id, name="x.iso", sha256="a" * 64, size_bytes=10, state="UPLOADING")
            session.add(iso)
            await session.flush()
            mig_vm.iso_image_id = iso.id
            assert await layout_svc.iso_source(mig_vm) is None
            iso.state = "READY"
            assert await layout_svc.iso_source(mig_vm) is not None

            # FaultTolerance gaps
            ft = FaultToleranceCoordinator(session, adm, clock)
            with pytest.raises(InvalidRequestError, match="experimental_colo"):
                await ft.enable_fault_tolerance(
                    project_id,
                    vm_id,
                    FaultToleranceEnableRequest(
                        secondary_node_id=node2_id, expected_generation=1, experimental_colo=False
                    ),
                    context=ctx,
                )
            with pytest.raises(PlacementRefusedError, match="not active"):
                await ft.failover_fault_tolerance(
                    project_id, vm_id, FaultToleranceFailoverRequest(expected_generation=1), context=ctx
                )
            with pytest.raises(PlacementRefusedError, match="not configured"):
                await ft.disable_fault_tolerance(project_id, vm_id, context=ctx)

            # OvaCoordinator gaps
            ova_coord = OvaCoordinator(
                session, adm, mgmt, StorageSupport(NodeRepository(session), None, ImageStore(tmp_path / "ova_store"))
            )
            with pytest.raises(OvaExportNotFoundError):
                await ova_coord.stream_ova_export(project_id, vm_id, uuid4())

            # ProjectService gaps
            psvc = ProjectService(session)
            p_other = Principal(user_id=uuid4(), display_name="u1", platform_admin=False)
            with pytest.raises(ProjectForbiddenError):
                await psvc.require_resource_permission(
                    p_other,
                    ResourceRef(project_id, "vm", vm_id),
                    ResourcePermission("vm.view", missing_as_forbidden=True),
                )
            with pytest.raises(ProjectForbiddenError):
                await psvc.require_acl_manager(p_other, project_id, "vm", vm_id)
            with pytest.raises(ProjectForbiddenError):
                await psvc._require_project_admin(p_other, project_id)
    finally:
        await db.dispose()
