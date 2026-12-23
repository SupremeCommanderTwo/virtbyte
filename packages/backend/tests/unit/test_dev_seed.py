"""
Development fixtures are repeatable in an isolated migrated PostgreSQL database.
"""

from dev_seed import LAB_PROJECT_ID, LOCAL_NODE_ID, seed_database
from sqlalchemy import delete, func, select

from virtbyte_backend.db import Database
from virtbyte_backend.domain.role_defaults import ROLE_VIEWER_ID
from virtbyte_backend.models import (
    BackupTarget,
    CloudInitSnippet,
    CustomRole,
    IdentityUser,
    Node,
    Project,
    ProjectMembership,
    SecurityGroup,
    SshKeyVault,
)


async def test_seed_database_is_idempotent_and_updates_the_node(database_url: str) -> None:
    await seed_database(
        database_url=database_url, agent_pin=b"a" * 32, agent_url="https://127.0.0.1:8443", node_name="first"
    )
    database = Database(database_url)
    models = (BackupTarget, CloudInitSnippet, IdentityUser, ProjectMembership, SecurityGroup, SshKeyVault)
    try:
        async with database.transaction() as session:
            counts = [await session.scalar(select(func.count()).select_from(model)) for model in models]
            assert all(count is not None and count > 0 for count in counts)
            assert await session.get(Project, LAB_PROJECT_ID) is not None

        await seed_database(
            database_url=database_url, agent_pin=b"b" * 32, agent_url="https://127.0.0.1:8444", node_name="second"
        )
        async with database.transaction() as session:
            assert [await session.scalar(select(func.count()).select_from(model)) for model in models] == counts
            node = await session.get(Node, LOCAL_NODE_ID)
            assert node is not None
            assert node.name == "second"
            assert node.endpoint == "https://127.0.0.1:8444"
            assert node.certificate_sha256 == b"b" * 32
    finally:
        await database.dispose()


async def test_seed_database_recreates_missing_role_and_backfills_user_profile(database_url: str) -> None:
    await seed_database(
        database_url=database_url, agent_pin=b"a" * 32, agent_url="https://127.0.0.1:8443", node_name="first"
    )
    database = Database(database_url)
    try:
        async with database.transaction() as session:
            await session.execute(delete(CustomRole).where(CustomRole.id == ROLE_VIEWER_ID))
            admin = await session.scalar(select(IdentityUser).where(IdentityUser.subject == "admin"))
            assert admin is not None
            admin.username = None
            admin.full_name = None
            admin.email = None
            admin.job_title = None
            admin.password_hash = None

        await seed_database(
            database_url=database_url, agent_pin=b"a" * 32, agent_url="https://127.0.0.1:8443", node_name="first"
        )
        async with database.transaction() as session:
            assert await session.get(CustomRole, ROLE_VIEWER_ID) is not None
            admin = await session.scalar(select(IdentityUser).where(IdentityUser.subject == "admin"))
            assert admin is not None
            assert admin.username == "admin"
            assert admin.full_name == "Alex Mercer"
            assert admin.email == "admin@virtbyte.local"
            assert admin.job_title == "Platform Administrator"
            assert admin.password_hash is not None
    finally:
        await database.dispose()
