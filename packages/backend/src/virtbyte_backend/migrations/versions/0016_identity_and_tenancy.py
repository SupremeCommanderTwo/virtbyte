"""
Enterprise identity (LDAP/SAML, custom roles, object ACLs) and tenancy (quotas, billing rates, usage metering).

Revision ID: 0016
Revises: 0015
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0016"
down_revision = "0015"


def upgrade() -> None:
    """
    Add Slice 22 identity/RBAC tables and Slice 27 tenancy quota columns and metering tables.
    """
    op.add_column(
        "projects",
        sa.Column("max_snapshot_bytes", sa.BigInteger(), server_default=str(100 << 30), nullable=False),
    )
    op.add_column(
        "projects",
        sa.Column("max_backup_bytes", sa.BigInteger(), server_default=str(200 << 30), nullable=False),
    )
    op.create_check_constraint("max_snapshot_non_negative", "projects", "max_snapshot_bytes >= 0")
    op.create_check_constraint("max_backup_non_negative", "projects", "max_backup_bytes >= 0")

    _create_identity_tables()
    _create_tenancy_tables()


def downgrade() -> None:
    """
    Drop Slice 27 tenancy and Slice 22 enterprise identity structures.
    """
    op.drop_index("ix_usage_samples_project_time", table_name="usage_samples")
    op.drop_table("usage_samples")
    op.drop_index("ix_billing_rates_project", table_name="billing_rates")
    op.drop_table("billing_rates")

    op.drop_index("ix_object_permissions_lookup", table_name="object_permissions")
    op.drop_table("object_permissions")
    op.drop_table("custom_roles")
    op.drop_index("ix_identity_providers_kind", table_name="identity_providers")
    op.drop_table("identity_providers")

    op.drop_constraint("ck_projects_max_backup_non_negative", "projects")
    op.drop_constraint("ck_projects_max_snapshot_non_negative", "projects")
    op.drop_column("projects", "max_backup_bytes")
    op.drop_column("projects", "max_snapshot_bytes")


def _create_identity_tables() -> None:
    """
    Create ``identity_providers``, ``custom_roles`` and ``object_permissions``.
    """
    op.create_table(
        "identity_providers",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(), unique=True, nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("config", JSONB(), server_default="{}", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        sa.CheckConstraint("kind IN ('ldap', 'saml')", name="kind_known"),
    )
    op.create_index("ix_identity_providers_kind", "identity_providers", ["kind"])

    op.create_table(
        "custom_roles",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(), unique=True, nullable=False),
        sa.Column("description", sa.String(), server_default="", nullable=False),
        sa.Column("permissions", JSONB(), server_default="[]", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
    )

    op.create_table(
        "object_permissions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("subject_user_id", sa.Uuid(), sa.ForeignKey("identity_users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("resource_kind", sa.String(), nullable=False),
        sa.Column("resource_id", sa.Uuid(), nullable=False),
        sa.Column("role_id", sa.Uuid(), sa.ForeignKey("custom_roles.id", ondelete="SET NULL"), nullable=True),
        sa.Column("permissions", JSONB(), server_default="[]", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.CheckConstraint(
            "resource_kind IN ('vm', 'pool', 'network', 'template', 'backup')", name="resource_kind_known"
        ),
    )
    op.create_index(
        "ix_object_permissions_lookup",
        "object_permissions",
        ["project_id", "subject_user_id", "resource_kind", "resource_id"],
    )


def _create_tenancy_tables() -> None:
    """
    Create ``billing_rates`` and ``usage_samples``.
    """
    op.create_table(
        "billing_rates",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=True),
        sa.Column("currency", sa.String(), server_default="USD", nullable=False),
        sa.Column("vcpu_hour_cents", sa.Integer(), server_default="2", nullable=False),
        sa.Column("memory_gib_hour_cents", sa.Integer(), server_default="1", nullable=False),
        sa.Column("storage_gib_hour_cents", sa.Integer(), server_default="1", nullable=False),
        sa.Column("backup_gib_hour_cents", sa.Integer(), server_default="1", nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.CheckConstraint("vcpu_hour_cents >= 0", name="vcpu_non_neg"),
        sa.CheckConstraint("memory_gib_hour_cents >= 0", name="mem_non_neg"),
        sa.CheckConstraint("storage_gib_hour_cents >= 0", name="storage_non_neg"),
        sa.CheckConstraint("backup_gib_hour_cents >= 0", name="backup_non_neg"),
    )
    op.create_index("ix_billing_rates_project", "billing_rates", ["project_id"])

    op.create_table(
        "usage_samples",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("sampled_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.Column("vm_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("running_vcpus", sa.Integer(), server_default="0", nullable=False),
        sa.Column("memory_bytes", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("storage_bytes", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("snapshot_bytes", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("backup_bytes", sa.BigInteger(), server_default="0", nullable=False),
    )
    op.create_index("ix_usage_samples_project_time", "usage_samples", ["project_id", "sampled_at"])
