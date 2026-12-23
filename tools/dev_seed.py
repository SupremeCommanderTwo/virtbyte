"""
Seed the local development database.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Final
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from virtbyte_backend.db import Database
from virtbyte_backend.domain.role_defaults import (
    DEFAULT_CUSTOM_ROLES,
    ROLE_OPERATOR_ID,
    ROLE_PROJECT_ADMIN_ID,
    ROLE_VIEWER_ID,
)
from virtbyte_backend.migrations import upgrade
from virtbyte_backend.models import (
    DEFAULT_CLUSTER_ID,
    DEFAULT_PROJECT_ID,
    AlarmRule,
    BackupTarget,
    BillingRate,
    CloudInitSnippet,
    ClusterResiliencePolicy,
    CustomRole,
    IdentityUser,
    Node,
    Project,
    ProjectMembership,
    ResourcePool,
    ResourceProfile,
    ScheduledTask,
    SecurityGroup,
    SshKeyVault,
    StoragePolicy,
    UsageSample,
)
from virtbyte_backend.security.passwords import hash_password
from virtbyte_backend.services.identity import LOCAL_ACCOUNT_ISSUER

__all__ = ["LOCAL_NODE_ID", "seed_database"]
LOCAL_NODE_ID = UUID("01900000-0000-7000-8000-000000000101")
LAB_PROJECT_ID = UUID("01900000-0000-7000-8000-000000000003")
# Valid public ed25519 key material reserved for documentation/dev fixtures only.
FIXTURE_SSH_PUBLIC_KEY: Final[str] = (
    "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAILM+devFixtureKeyMaterialNotUsedInProd00001 ops-fixture@virtbyte.local"
)
FIXTURE_SSH_FINGERPRINT: Final[str] = "SHA256:devFixtureKeyFingerprint00000000000000000000"


@dataclass(frozen=True, slots=True)
class SeedUser:
    """
    Development fixture identity, profile and project role.
    """

    username: str
    password: str = field(repr=False)
    display_name: str
    full_name: str
    email: str
    job_title: str
    is_admin: bool
    role_id: UUID


async def seed_database(*, database_url: str, agent_pin: bytes, agent_url: str, node_name: str) -> None:
    """
    Run migrations, register/refresh the local host node pin, and seed realistic idempotent fixtures.

    :param database_url: SQLAlchemy async database URL.
    :param agent_pin: 32-byte DER SHA-256 fingerprint presented by the local agent.
    :param agent_url: HTTPS endpoint where the local agent listens.
    :param node_name: display name for the local hypervisor node.
    """
    await upgrade(database_url)
    database = Database(database_url)
    now = datetime.now(UTC)

    try:
        async with database.transaction() as session:
            await _upsert_local_node(session, agent_pin=agent_pin, agent_url=agent_url, node_name=node_name)
            await _seed_projects(session)
            await _seed_cluster_resilience(session)

            await _seed_storage_policies(session)
            await _seed_profiles_and_rules(session, now=now)
            await _seed_project_libraries(session)
            await _seed_identity_and_metering(session, now=now)
    finally:
        await database.dispose()


async def _upsert_local_node(session: AsyncSession, *, agent_pin: bytes, agent_url: str, node_name: str) -> None:
    """
    Register or refresh the local host node so collector polling connects over mTLS immediately.

    :param session: active SQLAlchemy async session.
    :param agent_pin: 32-byte SHA-256 certificate fingerprint of the local agent.
    :param agent_url: HTTPS agent URL.
    :param node_name: hostname label for the node record.
    """
    existing = await session.get(Node, LOCAL_NODE_ID)
    if existing is None:
        by_endpoint = await session.scalar(select(Node).where(Node.endpoint == agent_url))
        existing = by_endpoint

    if existing is None:
        session.add(
            Node(
                id=LOCAL_NODE_ID,
                cluster_id=DEFAULT_CLUSTER_ID,
                name=node_name[:128],
                endpoint=agent_url,
                certificate_sha256=agent_pin,
            )
        )
        return

    existing.name = node_name[:128]
    existing.endpoint = agent_url
    existing.certificate_sha256 = agent_pin
    existing.revoked = False
    existing.connection_error = None


async def _seed_projects(session: AsyncSession) -> None:
    """
    Ensure secondary development project exists alongside Default.

    :param session: active SQLAlchemy async session.
    """
    lab = await session.get(Project, LAB_PROJECT_ID)
    if lab is None:
        existing_name = await session.scalar(select(Project).where(Project.name == "platform-lab"))
        if existing_name is None:
            session.add(
                Project(
                    id=LAB_PROJECT_ID,
                    name="platform-lab",
                    max_vms=25,
                    max_vcpus=64,
                    max_memory_bytes=128 << 30,
                    max_snapshot_bytes=50 << 30,
                    max_backup_bytes=100 << 30,
                )
            )


async def _seed_cluster_resilience(session: AsyncSession) -> None:
    """
    Seed default cluster HA/DRS policy and resource pools if missing.

    :param session: active SQLAlchemy async session.
    """
    policy = await session.scalar(
        select(ClusterResiliencePolicy).where(ClusterResiliencePolicy.cluster_id == DEFAULT_CLUSTER_ID)
    )
    if policy is None:
        session.add(
            ClusterResiliencePolicy(
                cluster_id=DEFAULT_CLUSTER_ID,
                ha_enabled=True,
                host_monitoring_enabled=True,
                admission_control_percent=20,
                restart_priority="medium",
                fencing_mode="shutdown",
                drs_enabled=True,
                drs_mode="partially_automated",
                drs_migration_threshold=3,
                target_imbalance_percent=15,
            )
        )

    for name, project_id, cpu_shares, mem_shares in (
        ("production-critical", DEFAULT_PROJECT_ID, 4000, 4000),
        ("dev-sandbox", LAB_PROJECT_ID, 1000, 1000),
    ):
        exists = await session.scalar(
            select(ResourcePool).where(ResourcePool.cluster_id == DEFAULT_CLUSTER_ID, ResourcePool.name == name)
        )
        if exists is None:
            session.add(
                ResourcePool(
                    cluster_id=DEFAULT_CLUSTER_ID,
                    project_id=project_id,
                    name=name,
                    cpu_shares=cpu_shares,
                    memory_shares=mem_shares,
                )
            )


async def _seed_storage_policies(session: AsyncSession) -> None:
    """
    Seed baseline storage policies.

    :param session: active SQLAlchemy async session.
    """
    specs = (
        ("nvme-direct", "Low-latency local NVMe directory pools", ["dir", "logical"], "none", "unmap"),
        ("nfs-shared", "Shared network filesystem storage tier", ["netfs"], "writeback", "unmap"),
    )
    for name, description, pool_types, cache, discard in specs:
        exists = await session.scalar(select(StoragePolicy).where(StoragePolicy.name == name))
        if exists is None:
            session.add(
                StoragePolicy(
                    name=name,
                    description=description,
                    pool_types=pool_types,
                    disk_cache=cache,
                    disk_discard=discard,
                )
            )


async def _seed_profiles_and_rules(session: AsyncSession, *, now: datetime) -> None:
    """
    Seed VM sizing profiles, alarm rules, and recurring schedules.

    :param session: active SQLAlchemy async session.
    :param now: current UTC timestamp.
    """
    profiles = (
        ("small-1x2", "1 vCPU, 2 GiB RAM, 20 GiB disk", {"vcpus": 1, "memory_mib": 2048, "disk_gib": 20}),
        ("standard-2x4", "2 vCPU, 4 GiB RAM, 40 GiB disk", {"vcpus": 2, "memory_mib": 4096, "disk_gib": 40}),
        ("compute-4x8", "4 vCPU, 8 GiB RAM, 80 GiB disk", {"vcpus": 4, "memory_mib": 8192, "disk_gib": 80}),
    )
    for name, description, spec in profiles:
        exists = await session.scalar(select(ResourceProfile).where(ResourceProfile.name == name))
        if exists is None:
            session.add(ResourceProfile(kind="vm", name=name, description=description, spec=spec))

    alarms = (
        ("host-high-cpu", "node", "cpu_percent", "gte", 90.0),
        ("host-high-memory", "node", "memory_percent", "gte", 85.0),
    )
    for name, target_kind, metric, operator, threshold in alarms:
        exists = await session.scalar(
            select(AlarmRule).where(AlarmRule.project_id == DEFAULT_PROJECT_ID, AlarmRule.name == name)
        )
        if exists is None:
            session.add(
                AlarmRule(
                    project_id=DEFAULT_PROJECT_ID,
                    name=name,
                    target_kind=target_kind,
                    metric=metric,
                    operator=operator,
                    threshold=threshold,
                    notify_email="ops@virtbyte.local",
                )
            )

    sched = await session.scalar(
        select(ScheduledTask).where(
            ScheduledTask.project_id == DEFAULT_PROJECT_ID, ScheduledTask.name == "nightly-metering"
        )
    )
    if sched is None:
        session.add(
            ScheduledTask(
                project_id=DEFAULT_PROJECT_ID,
                name="nightly-metering",
                action="sample_usage",
                cron_expr="0 2 * * *",
                next_run_at=now + timedelta(hours=6),
                last_status="SUCCEEDED",
            )
        )


async def _seed_project_libraries(session: AsyncSession) -> None:
    """
    Seed security groups, SSH keys, cloud-init snippets, and offsite backup target config.

    :param session: active SQLAlchemy async session.
    """
    await _seed_security_groups(session)
    await _seed_ssh_key(session)
    await _seed_cloud_init(session)
    await _seed_backup_target(session)


async def _seed_security_groups(session: AsyncSession) -> None:
    """
    Insert missing security group fixtures.

    :param session: Active transaction.
    :return: None after inserting missing fixtures.
    """
    sec_groups = (
        (
            "ssh-internal",
            "Allow SSH and ICMP diagnostics from private subnets",
            [
                {
                    "direction": "in",
                    "action": "accept",
                    "protocol": "tcp",
                    "port_start": 22,
                    "port_end": 22,
                    "cidr": "10.0.0.0/8",
                    "priority": 500,
                },
                {
                    "direction": "in",
                    "action": "accept",
                    "protocol": "icmp",
                    "port_start": None,
                    "port_end": None,
                    "cidr": "10.0.0.0/8",
                    "priority": 510,
                },
            ],
        ),
        (
            "web-ingress",
            "Allow HTTP and HTTPS ingress",
            [
                {
                    "direction": "in",
                    "action": "accept",
                    "protocol": "tcp",
                    "port_start": 80,
                    "port_end": 80,
                    "cidr": "0.0.0.0/0",
                    "priority": 400,
                },
                {
                    "direction": "in",
                    "action": "accept",
                    "protocol": "tcp",
                    "port_start": 443,
                    "port_end": 443,
                    "cidr": "0.0.0.0/0",
                    "priority": 410,
                },
            ],
        ),
    )
    for name, description, rules in sec_groups:
        exists = await session.scalar(
            select(SecurityGroup).where(SecurityGroup.project_id == DEFAULT_PROJECT_ID, SecurityGroup.name == name)
        )
        if exists is None:
            session.add(SecurityGroup(project_id=DEFAULT_PROJECT_ID, name=name, description=description, rules=rules))


async def _seed_ssh_key(session: AsyncSession) -> None:
    """
    Insert the development SSH key fixture when absent.

    :param session: Active transaction.
    :return: None after inserting missing fixtures.
    """
    ssh_exists = await session.scalar(
        select(SshKeyVault).where(SshKeyVault.project_id == DEFAULT_PROJECT_ID, SshKeyVault.name == "lab-ops-ed25519")
    )
    if ssh_exists is None:
        session.add(
            SshKeyVault(
                project_id=DEFAULT_PROJECT_ID,
                name="lab-ops-ed25519",
                public_key=FIXTURE_SSH_PUBLIC_KEY,
                fingerprint=FIXTURE_SSH_FINGERPRINT,
            )
        )


async def _seed_cloud_init(session: AsyncSession) -> None:
    """
    Insert missing cloud-init snippet fixtures.

    :param session: Active transaction.
    :return: None after inserting missing fixtures.
    """
    snippets = (
        (
            "ubuntu-guest-tools",
            "Install QEMU guest agent and diagnostic utilities",
            "#cloud-config\npackage_update: true\n",
            ["qemu-guest-agent", "curl", "htop"],
            "ubuntu",
        ),
        (
            "container-runtime",
            "Bootstrap minimal Linux host for container workloads",
            "#cloud-config\npackage_update: true\npackage_upgrade: true\n",
            ["qemu-guest-agent", "ca-certificates", "curl"],
            "ops",
        ),
    )
    existing_names = set(
        await session.scalars(select(CloudInitSnippet.name).where(CloudInitSnippet.project_id == DEFAULT_PROJECT_ID))
    )
    session.add_all(
        [
            CloudInitSnippet(
                project_id=DEFAULT_PROJECT_ID,
                name=name,
                description=description,
                user_data=user_data,
                packages=packages,
                default_username=default_username,
            )
            for name, description, user_data, packages, default_username in snippets
            if name not in existing_names
        ]
    )


async def _seed_backup_target(session: AsyncSession) -> None:
    """
    Insert the development backup target fixture when absent.

    :param session: Active transaction.
    :return: None after inserting missing fixtures.
    """
    target_exists = await session.scalar(
        select(BackupTarget).where(
            BackupTarget.project_id == DEFAULT_PROJECT_ID, BackupTarget.name == "local-minio-archive"
        )
    )
    if target_exists is None:
        session.add(
            BackupTarget(
                project_id=DEFAULT_PROJECT_ID,
                name="local-minio-archive",
                kind="s3-compatible",
                endpoint_url="https://127.0.0.1:9000",
                bucket="virtbyte-backups",
                access_key_id="minioadmin",
                secret_key_enc=hashlib.sha256(b"fixture-only").hexdigest(),
                encryption_enabled=True,
            )
        )


async def _seed_identity_and_metering(session: AsyncSession, *, now: datetime) -> None:
    """
    Seed identity users, project memberships, custom RBAC roles, billing rates, and metering samples.

    :param session: active SQLAlchemy async session.
    :param now: current UTC timestamp.
    """
    await _seed_builtin_roles(session)
    await _seed_users_and_memberships(session)
    await _seed_custom_roles(session)
    await _seed_billing_rate(session)
    await _seed_usage_samples(session, now)


async def _seed_builtin_roles(session: AsyncSession) -> None:
    """
    Insert missing built-in roles and flush them before membership creation.

    :param session: Active transaction.
    :return: None after inserting missing fixtures.
    """
    for role_id, name, description, perms in DEFAULT_CUSTOM_ROLES:
        existing_role = await session.scalar(select(CustomRole).where(CustomRole.name == name))
        if existing_role is None:
            session.add(CustomRole(id=role_id, name=name, description=description, permissions=list(perms)))

    await session.flush()


async def _seed_users_and_memberships(session: AsyncSession) -> None:
    """
    Insert development users and their project memberships.

    :param session: Active transaction.
    :return: None after inserting missing fixtures.
    """
    users = (
        SeedUser(
            "admin",
            "admin",
            "Alex Mercer",
            "Alex Mercer",
            "admin@virtbyte.local",
            "Platform Administrator",
            True,
            ROLE_PROJECT_ADMIN_ID,
        ),
        SeedUser(
            "operator",
            "operator",
            "Dana Scully",
            "Dana Scully",
            "operator@virtbyte.local",
            "Infrastructure Operator",
            False,
            ROLE_OPERATOR_ID,
        ),
        SeedUser(
            "auditor",
            "auditor",
            "Sam Rivera",
            "Sam Rivera",
            "auditor@virtbyte.local",
            "Security Auditor",
            False,
            ROLE_VIEWER_ID,
        ),
    )
    for fixture in users:
        user = await _seed_user(session, fixture)

        membership = await session.scalar(
            select(ProjectMembership).where(
                ProjectMembership.project_id == DEFAULT_PROJECT_ID, ProjectMembership.user_id == user.id
            )
        )
        if membership is None:
            session.add(ProjectMembership(project_id=DEFAULT_PROJECT_ID, user_id=user.id, role_id=fixture.role_id))


async def _seed_custom_roles(session: AsyncSession) -> None:
    """
    Insert the additional development roles when absent.

    :param session: Active transaction.
    :return: None after inserting missing fixtures.
    """
    custom_roles = (
        (
            "vm-operator",
            "Manage VM power, snapshots, and console",
            ["vm.view", "vm.operate", "vm.snapshot", "vm.console"],
        ),
        (
            "audit-viewer",
            "Inspect telemetry, quotas, and audit exports",
            ["vm.view", "monitoring.view", "tenancy.view", "audit.export"],
        ),
    )
    for name, description, permissions in custom_roles:
        exists = await session.scalar(select(CustomRole).where(CustomRole.name == name))
        if exists is None:
            session.add(CustomRole(name=name, description=description, permissions=permissions))


async def _seed_billing_rate(session: AsyncSession) -> None:
    """
    Insert the development project billing rate when absent.

    :param session: Active transaction.
    :return: None after inserting missing fixtures.
    """
    rate_exists = await session.scalar(select(BillingRate).where(BillingRate.project_id == DEFAULT_PROJECT_ID))
    if rate_exists is None:
        session.add(
            BillingRate(
                project_id=DEFAULT_PROJECT_ID,
                currency="USD",
                vcpu_hour_cents=3,
                memory_gib_hour_cents=2,
                storage_gib_hour_cents=1,
                backup_gib_hour_cents=1,
            )
        )


async def _seed_usage_samples(session: AsyncSession, now: datetime) -> None:
    """
    Populate example metering history for projects without samples.

    :param session: caller's seed transaction.
    :param now: current UTC timestamp.
    """
    existing_samples = (
        await session.scalars(select(UsageSample).where(UsageSample.project_id == DEFAULT_PROJECT_ID))
    ).all()
    if existing_samples:
        return

    session.add_all(
        [
            UsageSample(
                project_id=DEFAULT_PROJECT_ID,
                sampled_at=now - timedelta(hours=hours_ago),
                vm_count=vm_count,
                running_vcpus=vcpus,
                memory_bytes=mem_gib << 30,
                storage_bytes=stor_gib << 30,
                snapshot_bytes=4 << 30,
                backup_bytes=10 << 30,
            )
            for hours_ago, vm_count, vcpus, mem_gib, stor_gib in (
                (48, 2, 4, 8, 60),
                (24, 3, 6, 12, 85),
                (1, 3, 6, 12, 90),
            )
        ]
    )


async def _seed_user(session: AsyncSession, fixture: SeedUser) -> IdentityUser:
    """
    Insert the fixture user or fill missing profile fields.

    :param session: caller's seed transaction.
    :param fixture: fixture identity and profile.
    """
    user = await session.scalar(
        select(IdentityUser).where(
            IdentityUser.issuer.in_((LOCAL_ACCOUNT_ISSUER, "https://auth.virtbyte.local")),
            IdentityUser.subject == fixture.username,
        )
    )
    if user is None:
        user = IdentityUser(
            issuer=LOCAL_ACCOUNT_ISSUER,
            subject=fixture.username,
            username=fixture.username,
            display_name=fixture.display_name,
            full_name=fixture.full_name,
            email=fixture.email,
            job_title=fixture.job_title,
            timezone="UTC",
            password_hash=hash_password(fixture.password),
            platform_admin=fixture.is_admin,
        )
        session.add(user)
        await session.flush()
    else:
        if user.username is None:
            user.username = fixture.username
        if user.full_name is None:
            user.full_name = fixture.full_name
        if user.email is None:
            user.email = fixture.email
        if user.job_title is None:
            user.job_title = fixture.job_title
        if user.password_hash is None:
            user.password_hash = hash_password(fixture.password)

    return user
