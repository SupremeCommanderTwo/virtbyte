"""
Add cluster-shared NFS storage pool scope and canonical shared identity keys.

Revision ID: 0035
Revises: 0034
"""

import sqlalchemy as sa
from alembic import op

revision = "0035"
down_revision = "0034"


def upgrade() -> None:
    """
    Add ``cluster_id`` and ``shared_key`` columns for cluster-shared NFS pools.
    """
    op.add_column("storage_pools", sa.Column("shared_key", sa.String(), nullable=True))
    op.create_index("ix_storage_pools_shared_key", "storage_pools", ["shared_key"])

    op.add_column("managed_storage_pools", sa.Column("cluster_id", sa.Uuid(), nullable=True))
    op.add_column("managed_storage_pools", sa.Column("shared_key", sa.String(), nullable=True))
    op.create_foreign_key(None, "managed_storage_pools", "clusters", ["cluster_id"], ["id"], ondelete="SET NULL")
    op.create_index("ix_managed_storage_pools_cluster", "managed_storage_pools", ["cluster_id", "shared_key"])


def downgrade() -> None:
    """
    Remove cluster-shared NFS storage pool columns and indexes.
    """
    op.drop_index("ix_managed_storage_pools_cluster", table_name="managed_storage_pools")
    op.drop_column("managed_storage_pools", "shared_key")
    op.drop_column("managed_storage_pools", "cluster_id")
    op.drop_index("ix_storage_pools_shared_key", table_name="storage_pools")
    op.drop_column("storage_pools", "shared_key")
