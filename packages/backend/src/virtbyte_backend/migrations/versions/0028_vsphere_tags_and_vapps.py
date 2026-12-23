"""
Add vSphere tag categories, tags, tag assignments, and multi-tier vApp orchestration tables.

Revision ID: 0028
Revises: 0027
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0028"
down_revision = "0027"


def upgrade() -> None:
    """
    Create ``tag_categories``, ``tags``, ``tag_assignments``, ``vapps``, and ``vapp_members`` tables.
    """
    op.create_table(
        "tag_categories",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=True),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("cardinality", sa.String(16), server_default="multiple", nullable=False),
        sa.Column("associable_types", postgresql.JSONB(), server_default="[]", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("cardinality IN ('single', 'multiple')", name="ck_tag_categories_cardinality_known"),
    )
    op.create_index(
        "uq_tag_categories_global_name",
        "tag_categories",
        [sa.text("lower(name)")],
        unique=True,
        postgresql_where=sa.text("project_id IS NULL"),
    )
    op.create_index(
        "uq_tag_categories_project_name",
        "tag_categories",
        ["project_id", sa.text("lower(name)")],
        unique=True,
        postgresql_where=sa.text("project_id IS NOT NULL"),
    )

    op.create_table(
        "tags",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("category_id", sa.Uuid(), sa.ForeignKey("tag_categories.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("color", sa.String(24), server_default="indigo", nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("category_id", "name", name="uq_tags_category_name"),
    )
    op.create_index("ix_tags_category", "tags", ["category_id"])

    op.create_table(
        "tag_assignments",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tag_id", sa.Uuid(), sa.ForeignKey("tags.id", ondelete="CASCADE"), nullable=False),
        sa.Column("category_id", sa.Uuid(), sa.ForeignKey("tag_categories.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=True),
        sa.Column("resource_kind", sa.String(32), nullable=False),
        sa.Column("resource_id", sa.Uuid(), nullable=False),
        sa.Column(
            "assigned_by_user_id", sa.Uuid(), sa.ForeignKey("identity_users.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column("assigned_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("tag_id", "resource_kind", "resource_id", name="uq_tag_assignments_tag_resource"),
    )
    op.create_index("ix_tag_assignments_resource", "tag_assignments", ["resource_kind", "resource_id"])
    op.create_index("ix_tag_assignments_project_tag", "tag_assignments", ["project_id", "tag_id"])

    op.create_table(
        "vapps",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("owner_user_id", sa.Uuid(), sa.ForeignKey("identity_users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("shutdown_action", sa.String(16), server_default="shutdown", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("project_id", "name", name="uq_vapps_project_name"),
        sa.CheckConstraint("shutdown_action IN ('shutdown', 'poweroff')", name="ck_vapps_shutdown_action_known"),
    )
    op.create_index("ix_vapps_project", "vapps", ["project_id"])

    op.create_table(
        "vapp_members",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("vapp_id", sa.Uuid(), sa.ForeignKey("vapps.id", ondelete="CASCADE"), nullable=False),
        sa.Column("vm_id", sa.Uuid(), sa.ForeignKey("managed_vms.id", ondelete="CASCADE"), nullable=False),
        sa.Column("boot_order", sa.Integer(), server_default="1", nullable=False),
        sa.Column("start_delay_seconds", sa.Integer(), server_default="0", nullable=False),
        sa.Column("stop_delay_seconds", sa.Integer(), server_default="0", nullable=False),
        sa.Column("wait_for_guest", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("startup_action", sa.String(16), server_default="power_on", nullable=False),
        sa.UniqueConstraint("vapp_id", "vm_id", name="uq_vapp_members_vapp_vm"),
        sa.CheckConstraint(
            "boot_order >= 1 AND start_delay_seconds >= 0 AND stop_delay_seconds >= 0",
            name="ck_vapp_members_tier_delays_valid",
        ),
        sa.CheckConstraint("startup_action IN ('power_on', 'none')", name="ck_vapp_members_startup_action_known"),
    )
    op.create_index("ix_vapp_members_vapp_order", "vapp_members", ["vapp_id", "boot_order"])


def downgrade() -> None:
    """
    Drop ``vapp_members``, ``vapps``, ``tag_assignments``, ``tags``, and ``tag_categories``.
    """
    op.drop_index("ix_vapp_members_vapp_order", table_name="vapp_members")
    op.drop_table("vapp_members")

    op.drop_index("ix_vapps_project", table_name="vapps")
    op.drop_table("vapps")

    op.drop_index("ix_tag_assignments_project_tag", table_name="tag_assignments")
    op.drop_index("ix_tag_assignments_resource", table_name="tag_assignments")
    op.drop_table("tag_assignments")

    op.drop_index("ix_tags_category", table_name="tags")
    op.drop_table("tags")

    op.drop_index("uq_tag_categories_project_name", table_name="tag_categories")
    op.drop_index("uq_tag_categories_global_name", table_name="tag_categories")
    op.drop_table("tag_categories")
