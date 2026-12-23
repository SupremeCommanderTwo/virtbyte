"""
Managed host storage pools, storage policies, ISO library, OVA exports and disk move/export task kinds.

Revision ID: 0014
Revises: 0013
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0014"
down_revision = "0013"

PREVIOUS_KINDS = (
    "'claim', 'start', 'shutdown', 'provision', 'force_stop', 'configure',"
    " 'delete', 'cleanup', 'snapshot_create', 'snapshot_revert', 'snapshot_delete',"
    " 'backup_create', 'backup_restore', 'backup_delete'"
)
NEXT_KINDS = f"{PREVIOUS_KINDS}, 'disk_move', 'ova_export'"


def upgrade() -> None:
    """
    Create Slice 21 storage tables and columns and extend operation_tasks kinds.
    """
    op.drop_constraint("ck_operation_tasks_kind_known", "operation_tasks")
    op.create_check_constraint("kind_known", "operation_tasks", f"kind IN ({NEXT_KINDS})")

    _create_storage_tables()
    op.add_column(
        "managed_vms",
        sa.Column("iso_image_id", sa.Uuid(), sa.ForeignKey("iso_images.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column(
        "managed_vms",
        sa.Column(
            "storage_policy_id", sa.Uuid(), sa.ForeignKey("storage_policies.id", ondelete="SET NULL"), nullable=True
        ),
    )


def downgrade() -> None:
    """
    Drop Slice 21 storage columns and tables and restore operation_tasks kind constraint.
    """
    op.drop_column("managed_vms", "storage_policy_id")
    op.drop_column("managed_vms", "iso_image_id")

    op.drop_index("ix_ova_exports_vm", table_name="ova_exports")
    op.drop_table("ova_exports")
    op.drop_index("ix_iso_images_project", table_name="iso_images")

    op.drop_table("iso_images")
    op.drop_table("storage_policies")
    op.drop_table("managed_storage_pools")

    op.drop_constraint("ck_operation_tasks_kind_known", "operation_tasks")
    op.create_check_constraint("kind_known", "operation_tasks", f"kind IN ({PREVIOUS_KINDS})")


def _create_storage_tables() -> None:
    """
    Create ``managed_storage_pools``, ``storage_policies``, ``iso_images`` and ``ova_exports``.
    """
    _create_pools_and_policies()
    _create_isos_and_exports()


def _create_pools_and_policies() -> None:
    """
    Create ``managed_storage_pools`` and ``storage_policies`` tables.
    """
    op.create_table(
        "managed_storage_pools",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("node_id", sa.Uuid(), sa.ForeignKey("nodes.id"), nullable=False),
        sa.Column("libvirt_uuid", sa.Uuid(), nullable=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("pool_type", sa.String(), nullable=False),
        sa.Column("target_path", sa.String(), nullable=False),
        sa.Column("source_config", JSONB(), server_default="{}", nullable=False),
        sa.Column("autostart", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.UniqueConstraint("node_id", "name", name="uq_managed_storage_pools_name"),
        sa.CheckConstraint("pool_type IN ('dir', 'netfs', 'iscsi', 'logical')", name="pool_type_known"),
        sa.CheckConstraint("state IN ('ACTIVE', 'FAILED')", name="state_known"),
    )
    op.create_table(
        "storage_policies",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.String(), server_default="", nullable=False),
        sa.Column("pool_types", JSONB(), server_default="[]", nullable=False),
        sa.Column("disk_cache", sa.String(), nullable=True),
        sa.Column("disk_discard", sa.String(), nullable=True),
        sa.Column("read_iops_sec", sa.Integer(), nullable=True),
        sa.Column("write_iops_sec", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.UniqueConstraint("name", name="uq_storage_policies_name"),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 64", name="name_length"),
    )


def _create_isos_and_exports() -> None:
    """
    Create ``iso_images`` and ``ova_exports`` tables.
    """
    op.create_table(
        "iso_images",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("sha256", sa.String(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("artifact_path", sa.String(), nullable=True),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        sa.CheckConstraint("size_bytes > 0 AND size_bytes <= 4294967296", name="size_positive"),
        sa.CheckConstraint("state IN ('UPLOADING', 'READY', 'FAILED')", name="state_known"),
    )
    op.create_index("ix_iso_images_project", "iso_images", ["project_id", "id"])

    op.create_table(
        "ova_exports",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("vm_id", sa.Uuid(), nullable=False),
        sa.Column("node_id", sa.Uuid(), sa.ForeignKey("nodes.id"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("filename", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("sha256", sa.String(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["project_id", "vm_id"], ["managed_vms.project_id", "managed_vms.id"]),
        sa.CheckConstraint("state IN ('QUEUED', 'READY', 'FAILED')", name="state_known"),
    )
    op.create_index("ix_ova_exports_vm", "ova_exports", ["vm_id", "id"])
