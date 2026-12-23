"""
Storage pools, image versions and VM templates.

Revision ID: 0005
Revises: 0004

Differences from the Rust schema: image paths are relative to the configured image
directory, template defaults carry no hardware profile yet (that arrives with VM
configuration), and shared-storage identity tables are not created because Ceph
identity verification is not ported.
"""

from datetime import datetime

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"

SHA256 = "'^[0-9a-f]{64}$'"


def upgrade() -> None:
    """
    Create the tables and the template immutability trigger.
    """
    _create_pools()
    _create_images()
    _create_templates()


def downgrade() -> None:
    """
    Drop the tables and the trigger function.
    """
    for table in ("template_requests", "vm_templates", "image_versions", "storage_pools"):
        op.drop_table(table)

    op.execute("DROP FUNCTION IF EXISTS forbid_template_update()")


def _timestamp(name: str, *, default: str | None = None) -> sa.Column[datetime]:
    """
    Return a timestamptz column.

    :param name: the column name.
    :param default: the SQL default, which also makes the column required.
    """
    if default is None:
        return sa.Column(name, sa.DateTime(timezone=True))

    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.text(default))


def _create_pools() -> None:
    """
    Create ``storage_pools``.
    """
    op.create_table(
        "storage_pools",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("node_id", sa.Uuid(), sa.ForeignKey("nodes.id"), nullable=False),
        sa.Column("pool_uuid", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("capacity_bytes", sa.BigInteger(), nullable=False),
        sa.Column("allocation_bytes", sa.BigInteger(), nullable=False),
        sa.Column("available_bytes", sa.BigInteger(), nullable=False),
        sa.Column("target_path", sa.String()),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("node_id", "pool_uuid", name="uq_storage_pools_pool"),
        sa.CheckConstraint(
            "capacity_bytes >= 0 AND allocation_bytes >= 0 AND available_bytes >= 0", name="sizes_non_negative"
        ),
    )


def _create_images() -> None:
    """
    Create ``image_versions``.
    """
    op.create_table(
        "image_versions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("source_sha256", sa.String(), nullable=False),
        sa.Column("source_bytes", sa.BigInteger(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("source_path", sa.String()),
        sa.Column("artifact_path", sa.String()),
        sa.Column("sha256", sa.String()),
        sa.Column("file_bytes", sa.BigInteger()),
        sa.Column("virtual_bytes", sa.BigInteger()),
        sa.Column("source_format", sa.String()),
        sa.Column("claim_epoch", sa.BigInteger(), nullable=False, server_default="0"),
        _timestamp("lease_until"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_code", sa.String()),
        _timestamp("created_at", default="clock_timestamp()"),
        sa.UniqueConstraint("project_id", "id", name="uq_image_versions_project_id"),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        sa.CheckConstraint(f"source_sha256 ~ {SHA256}", name="source_sha256_hex"),
        sa.CheckConstraint("source_bytes > 0 AND source_bytes <= 1073741824", name="source_size"),
        sa.CheckConstraint("state IN ('UPLOADING', 'PENDING', 'VALIDATING', 'READY', 'FAILED')", name="state_known"),
        sa.CheckConstraint(
            "state <> 'READY' OR (artifact_path IS NOT NULL AND sha256 IS NOT NULL"
            " AND file_bytes IS NOT NULL AND virtual_bytes IS NOT NULL"
            " AND source_format IS NOT NULL"
            f" AND sha256 ~ {SHA256}"
            " AND file_bytes > 0 AND file_bytes <= 2147483648"
            " AND virtual_bytes > 0 AND virtual_bytes <= 137438953472"
            " AND source_format IN ('raw', 'qcow2'))",
            name="ready_descriptor",
        ),
    )
    op.create_index(
        "uq_image_versions_source_path",
        "image_versions",
        ["source_path"],
        unique=True,
        postgresql_where=sa.text("source_path IS NOT NULL"),
    )
    op.create_index(
        "uq_image_versions_artifact_path",
        "image_versions",
        ["artifact_path"],
        unique=True,
        postgresql_where=sa.text("artifact_path IS NOT NULL"),
    )
    op.create_index(
        "ix_image_versions_queue",
        "image_versions",
        ["created_at"],
        postgresql_where=sa.text("state IN ('PENDING', 'VALIDATING')"),
    )
    op.create_index("ix_image_versions_project", "image_versions", ["project_id", "id"])


def _create_templates() -> None:
    """
    Create the template tables and make templates immutable.
    """
    op.create_table(
        "vm_templates",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("image_version_id", sa.Uuid(), nullable=False),
        sa.Column("vcpus", sa.Integer(), nullable=False),
        sa.Column("memory_mib", sa.BigInteger(), nullable=False),
        sa.Column("disk_gib", sa.BigInteger(), nullable=False),
        _timestamp("created_at", default="clock_timestamp()"),
        sa.ForeignKeyConstraint(["project_id", "image_version_id"], ["image_versions.project_id", "image_versions.id"]),
        sa.UniqueConstraint("project_id", "id", name="uq_vm_templates_project_id"),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        sa.CheckConstraint("vcpus BETWEEN 1 AND 256", name="vcpus_range"),
        sa.CheckConstraint("memory_mib BETWEEN 64 AND 1048576", name="memory_range"),
        sa.CheckConstraint("disk_gib BETWEEN 1 AND 1024", name="disk_range"),
    )
    op.create_index("ix_vm_templates_project", "vm_templates", ["project_id", "id"])

    op.create_table(
        "template_requests",
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("actor", sa.String(), nullable=False),
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("request_hash", sa.LargeBinary(), nullable=False),
        sa.Column("template_id", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint("project_id", "actor", "key"),
        sa.ForeignKeyConstraint(["project_id", "template_id"], ["vm_templates.project_id", "vm_templates.id"]),
        sa.CheckConstraint("length(key) BETWEEN 1 AND 128", name="key_length"),
        sa.CheckConstraint("octet_length(request_hash) = 32", name="hash_size"),
    )

    op.execute(
        "CREATE FUNCTION forbid_template_update() RETURNS trigger"
        " LANGUAGE plpgsql AS $$"
        " BEGIN RAISE EXCEPTION 'templates are immutable; create a new one';"
        " END; $$"
    )
    op.execute(
        "CREATE TRIGGER vm_templates_immutable BEFORE UPDATE ON vm_templates"
        " FOR EACH ROW EXECUTE FUNCTION forbid_template_update()"
    )
