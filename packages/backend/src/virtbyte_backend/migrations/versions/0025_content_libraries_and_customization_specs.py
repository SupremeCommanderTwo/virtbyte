"""
Add content_libraries, content_library_items, and customization_specs tables.

Revision ID: 0025
Revises: 0024
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0025"
down_revision = "0024"

SHA256_PATTERN = "'^[0-9a-f]{64}$'"


def upgrade() -> None:
    """
    Create Content Library and OS Customization Specification tables.
    """
    op.create_table(
        "content_libraries",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("library_type", sa.String(), server_default="local", nullable=False),
        sa.Column("subscription_url", sa.String(), nullable=True),
        sa.Column("auto_sync", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("sync_interval_minutes", sa.Integer(), server_default="60", nullable=False),
        sa.Column("sync_status", sa.String(), server_default="idle", nullable=False),
        sa.Column("sync_error", sa.String(), nullable=True),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("description", sa.String(), server_default="", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.UniqueConstraint("project_id", "name", name="uq_content_libraries_project_name"),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 64", name="name_length"),
        sa.CheckConstraint("library_type IN ('local', 'subscribed')", name="library_type_known"),
        sa.CheckConstraint("sync_status IN ('idle', 'syncing', 'synced', 'failed')", name="sync_status_known"),
        sa.CheckConstraint("sync_interval_minutes BETWEEN 5 AND 10080", name="sync_interval_bounds"),
    )
    op.create_index("ix_content_libraries_project", "content_libraries", ["project_id", "id"])

    op.create_table(
        "content_library_items",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("library_id", sa.Uuid(), sa.ForeignKey("content_libraries.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("item_type", sa.String(), nullable=False),
        sa.Column("version", sa.String(), server_default="1.0", nullable=False),
        sa.Column("os_family", sa.String(), nullable=True),
        sa.Column("sha256", sa.String(), nullable=False),
        sa.Column("file_bytes", sa.BigInteger(), nullable=False),
        sa.Column("virtual_bytes", sa.BigInteger(), nullable=True),
        sa.Column("source_url", sa.String(), nullable=True),
        sa.Column("cached_image_id", sa.Uuid(), sa.ForeignKey("image_versions.id", ondelete="SET NULL"), nullable=True),
        sa.Column("cached_iso_id", sa.Uuid(), sa.ForeignKey("iso_images.id", ondelete="SET NULL"), nullable=True),
        sa.Column("checksum_verified", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.UniqueConstraint("library_id", "name", "version", name="uq_content_library_items_ver"),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        sa.CheckConstraint("length(version) BETWEEN 1 AND 64", name="version_length"),
        sa.CheckConstraint("item_type IN ('qcow2', 'raw', 'iso')", name="item_type_known"),
        sa.CheckConstraint(f"sha256 ~ {SHA256_PATTERN}", name="sha256_hex"),
        sa.CheckConstraint("file_bytes > 0 AND file_bytes <= 4294967296", name="file_bytes_bounds"),
    )
    op.create_index("ix_content_library_items_project", "content_library_items", ["project_id", "library_id", "id"])

    op.create_table(
        "customization_specs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("os_family", sa.String(), server_default="linux", nullable=False),
        sa.Column("hostname_pattern", sa.String(), server_default="{name}", nullable=False),
        sa.Column("username", sa.String(), server_default="ubuntu", nullable=False),
        sa.Column("ssh_authorized_keys", JSONB, server_default="[]", nullable=False),
        sa.Column("timezone", sa.String(), nullable=True),
        sa.Column("dns_domain", sa.String(), nullable=True),
        sa.Column("ntp_servers", JSONB, server_default="[]", nullable=False),
        sa.Column("dhcp4", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("ipv4_cidr", sa.String(), nullable=True),
        sa.Column("gateway4", sa.String(), nullable=True),
        sa.Column("nameservers", JSONB, server_default="[]", nullable=False),
        sa.Column("packages", JSONB, server_default="[]", nullable=False),
        sa.Column("description", sa.String(), server_default="", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.UniqueConstraint("project_id", "name", name="uq_customization_specs_project_name"),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 64", name="name_length"),
        sa.CheckConstraint("os_family IN ('linux', 'windows')", name="os_family_known"),
    )
    op.create_index("ix_customization_specs_project", "customization_specs", ["project_id", "id"])


def downgrade() -> None:
    """
    Drop Content Library and OS Customization Specification tables.
    """
    op.drop_index("ix_customization_specs_project", table_name="customization_specs")
    op.drop_table("customization_specs")

    op.drop_index("ix_content_library_items_project", table_name="content_library_items")
    op.drop_table("content_library_items")

    op.drop_index("ix_content_libraries_project", table_name="content_libraries")
    op.drop_table("content_libraries")
