"""
Add user_quotas table for per-user global and project-scoped resource caps.

Revision ID: 0026
Revises: 0025
"""

import sqlalchemy as sa
from alembic import op

revision = "0026"
down_revision = "0025"


def upgrade() -> None:
    """
    Create ``user_quotas`` table with partial unique indexes for global and per-project scopes.
    """
    op.create_table(
        "user_quotas",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("identity_users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=True),
        sa.Column("max_vms", sa.BigInteger(), nullable=True),
        sa.Column("max_vcpus", sa.BigInteger(), nullable=True),
        sa.Column("max_memory_bytes", sa.BigInteger(), nullable=True),
        sa.Column("max_disk_bytes", sa.BigInteger(), nullable=True),
        sa.Column("max_snapshot_bytes", sa.BigInteger(), nullable=True),
        sa.Column("max_backup_bytes", sa.BigInteger(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.CheckConstraint("max_vms IS NULL OR max_vms >= 0", name="max_vms_non_negative"),
        sa.CheckConstraint("max_vcpus IS NULL OR max_vcpus >= 0", name="max_vcpus_non_negative"),
        sa.CheckConstraint("max_memory_bytes IS NULL OR max_memory_bytes >= 0", name="max_memory_non_negative"),
        sa.CheckConstraint("max_disk_bytes IS NULL OR max_disk_bytes >= 0", name="max_disk_non_negative"),
        sa.CheckConstraint("max_snapshot_bytes IS NULL OR max_snapshot_bytes >= 0", name="max_snapshot_non_negative"),
        sa.CheckConstraint("max_backup_bytes IS NULL OR max_backup_bytes >= 0", name="max_backup_non_negative"),
    )
    op.create_index(
        "uq_user_quotas_global",
        "user_quotas",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("project_id IS NULL"),
    )
    op.create_index(
        "uq_user_quotas_project",
        "user_quotas",
        ["project_id", "user_id"],
        unique=True,
        postgresql_where=sa.text("project_id IS NOT NULL"),
    )


def downgrade() -> None:
    """
    Drop ``user_quotas`` table and indexes.
    """
    op.drop_index("uq_user_quotas_project", table_name="user_quotas")
    op.drop_index("uq_user_quotas_global", table_name="user_quotas")
    op.drop_table("user_quotas")
