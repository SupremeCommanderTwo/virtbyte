"""
Clusters, nodes, enrollment invitations and the management audit.

Revision ID: 0002
Revises: 0001

Differences from the Rust schema, which had agents push reports: there are no
session epochs or report sequences, and nodes carry the agent ``endpoint`` and the
collector's ``last_attempt_at`` and ``connection_error`` instead.
"""

from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"

DEFAULT_CLUSTER_ID = "01900000-0000-7000-8000-000000000001"


def upgrade() -> None:
    """
    Create the cluster, node and enrollment tables and the default cluster.
    """
    _create_clusters()
    _create_nodes()
    _create_enrollments()
    _create_audit()


def downgrade() -> None:
    """
    Drop every table of this revision.
    """
    for table in ("management_audit", "enrollments", "nodes", "clusters"):
        op.drop_table(table)


def _timestamp(name: str, *, default: bool = False) -> sa.Column[datetime]:
    """
    Return a timestamptz column.

    :param name: the column name.
    :param default: whether it defaults to the transaction time and is required.
    """
    if default:
        return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())

    return sa.Column(name, sa.DateTime(timezone=True))


def _create_clusters() -> None:
    """
    Create ``clusters`` and seed the default cluster.
    """
    op.create_table(
        "clusters",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        _timestamp("created_at", default=True),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
    )
    op.create_index("uq_clusters_lower_name", "clusters", [sa.text("lower(name)")], unique=True)
    op.execute(
        sa.text("INSERT INTO clusters (id, name) VALUES (:id, 'Default')").bindparams(
            sa.bindparam("id", UUID(DEFAULT_CLUSTER_ID), type_=sa.Uuid())
        )
    )


def _create_nodes() -> None:
    """
    Create ``nodes``.
    """
    op.create_table(
        "nodes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("cluster_id", sa.Uuid(), sa.ForeignKey("clusters.id"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("endpoint", sa.String(), nullable=False),
        sa.Column("certificate_sha256", sa.LargeBinary(), nullable=False, unique=True),
        sa.Column("revoked", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("maintenance", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("maintenance_reason", sa.String()),
        sa.Column("configuration_version", sa.BigInteger(), nullable=False, server_default="0"),
        _timestamp("last_seen_at"),
        _timestamp("last_attempt_at"),
        sa.Column("connection_error", sa.String()),
        sa.Column("host", postgresql.JSONB()),
        _timestamp("host_received_at"),
        sa.Column("host_error", sa.String()),
        sa.Column("hypervisor", postgresql.JSONB()),
        _timestamp("hypervisor_received_at"),
        sa.Column("hypervisor_error", sa.String()),
        sa.Column("collected_at_unix_ms", sa.BigInteger()),
        _timestamp("created_at", default=True),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        sa.CheckConstraint("octet_length(certificate_sha256) = 32", name="pin_size"),
        sa.CheckConstraint("configuration_version >= 0", name="version_non_negative"),
        sa.CheckConstraint(
            "(maintenance AND maintenance_reason IS NOT NULL"
            " AND length(maintenance_reason) BETWEEN 1 AND 512)"
            " OR (NOT maintenance AND maintenance_reason IS NULL)",
            name="maintenance_reason_valid",
        ),
    )
    op.create_index("ix_nodes_cluster_cursor", "nodes", ["cluster_id", "id"])


def _create_enrollments() -> None:
    """
    Create ``enrollments``.
    """
    op.create_table(
        "enrollments",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("cluster_id", sa.Uuid(), sa.ForeignKey("clusters.id"), nullable=False),
        sa.Column("node_id", sa.Uuid(), nullable=False, unique=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False, unique=True),
        sa.Column("agent_endpoint", sa.String(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("csr_hash", sa.LargeBinary()),
        sa.Column("public_key_hash", sa.LargeBinary(), unique=True),
        sa.Column("result", postgresql.JSONB()),
        _timestamp("created_at", default=True),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        sa.CheckConstraint("kind IN ('local', 'remote')", name="kind_known"),
        sa.CheckConstraint("octet_length(token_hash) = 32", name="token_hash_size"),
        sa.CheckConstraint("(csr_hash IS NULL) = (result IS NULL)", name="consumed_whole"),
    )
    op.create_index("ix_enrollments_cluster_cursor", "enrollments", ["cluster_id", "id"])


def _create_audit() -> None:
    """
    Create ``management_audit``.
    """
    op.create_table(
        "management_audit",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("cluster_id", sa.Uuid(), sa.ForeignKey("clusters.id"), nullable=False),
        sa.Column("enrollment_id", sa.Uuid(), sa.ForeignKey("enrollments.id")),
        sa.Column("node_id", sa.Uuid(), sa.ForeignKey("nodes.id")),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("actor", sa.String(), nullable=False),
        sa.Column("request_id", sa.String(), nullable=False),
        sa.Column("details", postgresql.JSONB(), nullable=False, server_default="{}"),
        _timestamp("recorded_at", default=True),
    )
    op.create_index("ix_management_audit_node_cursor", "management_audit", ["node_id", "id"])
