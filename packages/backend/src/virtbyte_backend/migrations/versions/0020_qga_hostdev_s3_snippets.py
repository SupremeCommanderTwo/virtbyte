"""
QGA & host passthrough reservations, S3 backup replication targets, SSH keys and cloud-init snippets.

Revision ID: 0020
Revises: 0019
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0020"
down_revision = "0019"


def upgrade() -> None:
    """
    Create ``host_devices``, ``backup_targets``, ``ssh_keys``, and ``cloud_init_snippets`` tables and columns.
    """
    op.create_table(
        "host_devices",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("node_id", sa.Uuid(), sa.ForeignKey("nodes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("device_name", sa.String(), nullable=False),
        sa.Column("capability", sa.String(), nullable=False),
        sa.Column("vendor_id", sa.String(), nullable=True),
        sa.Column("vendor_name", sa.String(), nullable=True),
        sa.Column("product_id", sa.String(), nullable=True),
        sa.Column("product_name", sa.String(), nullable=True),
        sa.Column("pci_domain", sa.String(), nullable=True),
        sa.Column("pci_bus", sa.String(), nullable=True),
        sa.Column("pci_slot", sa.String(), nullable=True),
        sa.Column("pci_function", sa.String(), nullable=True),
        sa.Column("driver", sa.String(), nullable=True),
        sa.Column("iommu_group", sa.Integer(), nullable=True),
        sa.Column("vm_id", sa.Uuid(), sa.ForeignKey("managed_vms.id", ondelete="SET NULL"), nullable=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="SET NULL"), nullable=True),
        sa.Column("detached_from_host", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.UniqueConstraint("node_id", "device_name", name="uq_host_devices_node_device"),
    )
    op.create_index("ix_host_devices_vm", "host_devices", ["vm_id"])

    op.create_table(
        "backup_targets",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), server_default="s3", nullable=False),
        sa.Column("endpoint_url", sa.String(), nullable=False),
        sa.Column("bucket", sa.String(), nullable=False),
        sa.Column("region", sa.String(), server_default="us-east-1", nullable=False),
        sa.Column("prefix", sa.String(), server_default="virtbyte/", nullable=False),
        sa.Column("access_key_id", sa.String(), nullable=False),
        sa.Column("secret_key_enc", sa.String(), nullable=False),
        sa.Column("encryption_enabled", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.UniqueConstraint("project_id", "name", name="uq_backup_targets_project_name"),
        sa.CheckConstraint("kind IN ('s3', 's3-compatible')", name="kind_known"),
    )

    op.create_table(
        "ssh_keys",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("public_key", sa.String(), nullable=False),
        sa.Column("fingerprint", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.UniqueConstraint("project_id", "name", name="uq_ssh_keys_project_name"),
    )

    op.create_table(
        "cloud_init_snippets",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=True),
        sa.Column("user_data", sa.String(), nullable=False),
        sa.Column("packages", JSONB(), server_default="[]", nullable=False),
        sa.Column("default_username", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.UniqueConstraint("project_id", "name", name="uq_cloud_init_snippets_project_name"),
    )

    op.add_column("network_ports", sa.Column("security_group_name", sa.String(), nullable=True))
    op.add_column(
        "vm_backups",
        sa.Column(
            "replicated_target_id", sa.Uuid(), sa.ForeignKey("backup_targets.id", ondelete="SET NULL"), nullable=True
        ),
    )
    op.add_column("vm_backups", sa.Column("replicated_object_key", sa.String(), nullable=True))
    op.add_column("vm_backups", sa.Column("encrypted", sa.Boolean(), server_default="false", nullable=False))


def downgrade() -> None:
    """
    Drop QGA/hostdev/S3/snippet extensions cleanly.
    """
    op.drop_column("vm_backups", "encrypted")
    op.drop_column("vm_backups", "replicated_object_key")
    op.drop_column("vm_backups", "replicated_target_id")
    op.drop_column("network_ports", "security_group_name")

    op.drop_table("cloud_init_snippets")
    op.drop_table("ssh_keys")
    op.drop_table("backup_targets")

    op.drop_index("ix_host_devices_vm", table_name="host_devices")
    op.drop_table("host_devices")
