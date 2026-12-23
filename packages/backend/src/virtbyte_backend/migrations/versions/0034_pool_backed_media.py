"""
Store project ISOs and boot disk images directly in libvirt storage pool volumes.

Revision ID: 0034
Revises: 0033
"""

import sqlalchemy as sa
from alembic import op

revision = "0034"
down_revision = "0033"

SHA256 = r"'^[0-9a-f]{64}$'"


def upgrade() -> None:
    """
    Add libvirt pool location columns to ``image_versions`` and ``iso_images``.
    """
    op.add_column("image_versions", sa.Column("node_id", sa.Uuid(), nullable=True))
    op.add_column("image_versions", sa.Column("pool_uuid", sa.Uuid(), nullable=True))
    op.add_column("image_versions", sa.Column("volume_name", sa.String(), nullable=True))
    op.create_foreign_key(None, "image_versions", "nodes", ["node_id"], ["id"], ondelete="SET NULL")

    op.drop_constraint("ready_descriptor", "image_versions", type_="check")
    op.create_check_constraint(
        "ready_descriptor",
        "image_versions",
        "state <> 'READY' OR ("
        "(artifact_path IS NOT NULL OR (node_id IS NOT NULL AND pool_uuid IS NOT NULL AND volume_name IS NOT NULL))"
        " AND sha256 IS NOT NULL AND file_bytes IS NOT NULL AND virtual_bytes IS NOT NULL"
        " AND source_format IS NOT NULL"
        f" AND sha256 ~ {SHA256}"
        " AND file_bytes > 0 AND file_bytes <= 2147483648"
        " AND virtual_bytes > 0 AND virtual_bytes <= 137438953472"
        " AND source_format IN ('raw', 'qcow2'))",
    )

    op.add_column("iso_images", sa.Column("node_id", sa.Uuid(), nullable=True))
    op.add_column("iso_images", sa.Column("pool_uuid", sa.Uuid(), nullable=True))
    op.add_column("iso_images", sa.Column("volume_name", sa.String(), nullable=True))
    op.create_foreign_key(None, "iso_images", "nodes", ["node_id"], ["id"], ondelete="SET NULL")


def downgrade() -> None:
    """
    Remove libvirt pool location columns from ``image_versions`` and ``iso_images``.
    """
    op.drop_constraint("fk_iso_images_node_id_nodes", "iso_images", type_="foreignkey")
    op.drop_column("iso_images", "volume_name")
    op.drop_column("iso_images", "pool_uuid")
    op.drop_column("iso_images", "node_id")

    op.drop_constraint("ready_descriptor", "image_versions", type_="check")
    op.create_check_constraint(
        "ready_descriptor",
        "image_versions",
        "state <> 'READY' OR (artifact_path IS NOT NULL AND sha256 IS NOT NULL"
        " AND file_bytes IS NOT NULL AND virtual_bytes IS NOT NULL"
        " AND source_format IS NOT NULL"
        f" AND sha256 ~ {SHA256}"
        " AND file_bytes > 0 AND file_bytes <= 2147483648"
        " AND virtual_bytes > 0 AND virtual_bytes <= 137438953472"
        " AND source_format IN ('raw', 'qcow2'))",
    )

    op.drop_constraint("fk_image_versions_node_id_nodes", "image_versions", type_="foreignkey")
    op.drop_column("image_versions", "volume_name")
    op.drop_column("image_versions", "pool_uuid")
    op.drop_column("image_versions", "node_id")
