"""
Live migration (Slice 29), Cluster HA & DRS (Slice 30), and Fault Tolerance (Slice 31).

Revision ID: 0018
Revises: 0017
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0018"
down_revision = "0017"

PREVIOUS_KINDS = (
    "'claim', 'start', 'shutdown', 'provision', 'force_stop', 'configure',"
    " 'delete', 'cleanup', 'snapshot_create', 'snapshot_revert', 'snapshot_delete',"
    " 'backup_create', 'backup_restore', 'backup_delete', 'disk_move', 'ova_export',"
    " 'hot_plug_cpu_mem', 'hot_plug_device', 'disk_resize', 'vm_clone'"
)
NEXT_KINDS = f"{PREVIOUS_KINDS}, 'live_migrate', 'ft_configure'"


def upgrade() -> None:
    """
    Extend operation tasks and create live migration, HA/DRS, and fault tolerance tables.
    """
    op.drop_constraint("ck_operation_tasks_kind_known", "operation_tasks")
    op.create_check_constraint("kind_known", "operation_tasks", f"kind IN ({NEXT_KINDS})")

    _create_migration_operations()
    _create_cluster_resilience()
    _create_fault_tolerance()


def downgrade() -> None:
    """
    Drop Slice 29, 30 and 31 tables cleanly.
    """
    op.drop_table("fault_tolerance_pairs")
    op.drop_index("ix_drs_recommendations_cluster", table_name="drs_recommendations")
    op.drop_table("drs_recommendations")

    op.drop_index("ix_ha_failover_events_cluster", table_name="ha_failover_events")
    op.drop_table("ha_failover_events")
    op.drop_table("affinity_rules")

    op.drop_table("resource_pools")
    op.drop_table("cluster_resilience_policies")

    op.drop_index("ix_migration_operations_vm", table_name="migration_operations")
    op.drop_table("migration_operations")

    op.drop_constraint("ck_operation_tasks_kind_known", "operation_tasks")
    op.create_check_constraint("kind_known", "operation_tasks", f"kind IN ({PREVIOUS_KINDS})")


def _create_migration_operations() -> None:
    """
    Create live migration tracking table.
    """
    op.create_table(
        "migration_operations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("vm_id", sa.Uuid(), sa.ForeignKey("managed_vms.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_node_id", sa.Uuid(), sa.ForeignKey("nodes.id"), nullable=False),
        sa.Column("target_node_id", sa.Uuid(), sa.ForeignKey("nodes.id"), nullable=False),
        sa.Column("task_id", sa.Uuid(), sa.ForeignKey("operation_tasks.id", ondelete="SET NULL"), nullable=True),
        sa.Column("mode", sa.String(), server_default="live", nullable=False),
        sa.Column("state", sa.String(), server_default="planned", nullable=False),
        sa.Column("bandwidth_mbps", sa.Integer(), server_default="0", nullable=False),
        sa.Column("max_downtime_ms", sa.Integer(), server_default="300", nullable=False),
        sa.Column("post_copy", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("auto_converge", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("encrypted", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("shared_storage_verified", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("progress_percent", sa.Integer(), server_default="0", nullable=False),
        sa.Column("error_message", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("mode IN ('live', 'offline')", name="mode_known"),
        sa.CheckConstraint(
            "state IN ('planned', 'preparing', 'transferring', 'completed', 'failed', 'aborted')",
            name="state_known",
        ),
        sa.CheckConstraint("progress_percent BETWEEN 0 AND 100", name="progress_range"),
    )
    op.create_index("ix_migration_operations_vm", "migration_operations", ["vm_id", "created_at"])


def _create_cluster_resilience() -> None:
    """
    Create Cluster HA policies, resource pools, affinity rules, HA failovers and DRS tables.
    """
    op.create_table(
        "cluster_resilience_policies",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("cluster_id", sa.Uuid(), sa.ForeignKey("clusters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("ha_enabled", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("host_monitoring_enabled", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("admission_control_percent", sa.Integer(), server_default="25", nullable=False),
        sa.Column("restart_priority", sa.String(), server_default="medium", nullable=False),
        sa.Column("fencing_mode", sa.String(), server_default="shutdown", nullable=False),
        sa.Column("drs_enabled", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("drs_mode", sa.String(), server_default="manual", nullable=False),
        sa.Column("drs_migration_threshold", sa.Integer(), server_default="3", nullable=False),
        sa.Column("target_imbalance_percent", sa.Integer(), server_default="15", nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("cluster_id", name="uq_cluster_resilience_cluster"),
        sa.CheckConstraint("admission_control_percent BETWEEN 0 AND 90", name="admission_range"),
        sa.CheckConstraint("restart_priority IN ('low', 'medium', 'high')", name="restart_priority_known"),
        sa.CheckConstraint("fencing_mode IN ('watchdog', 'power_cycle', 'shutdown', 'manual')", name="fencing_known"),
        sa.CheckConstraint("drs_mode IN ('manual', 'partially_automated', 'fully_automated')", name="drs_mode_known"),
        sa.CheckConstraint("drs_migration_threshold BETWEEN 1 AND 5", name="drs_threshold_range"),
    )

    op.create_table(
        "resource_pools",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("cluster_id", sa.Uuid(), sa.ForeignKey("clusters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="SET NULL"), nullable=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("cpu_shares", sa.Integer(), server_default="1000", nullable=False),
        sa.Column("cpu_reservation_cores", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cpu_limit_cores", sa.Integer(), nullable=True),
        sa.Column("memory_shares", sa.Integer(), server_default="1000", nullable=False),
        sa.Column("memory_reservation_mb", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("memory_limit_mb", sa.BigInteger(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("cluster_id", "name", name="uq_resource_pools_cluster_name"),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        sa.CheckConstraint("cpu_shares BETWEEN 100 AND 100000", name="cpu_shares_range"),
        sa.CheckConstraint("memory_shares BETWEEN 100 AND 100000", name="memory_shares_range"),
    )

    op.create_table(
        "affinity_rules",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("cluster_id", sa.Uuid(), sa.ForeignKey("clusters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("rule_type", sa.String(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("vm_ids_json", JSONB(), server_default="[]", nullable=False),
        sa.Column("node_ids_json", JSONB(), server_default="[]", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("cluster_id", "name", name="uq_affinity_rules_cluster_name"),
        sa.CheckConstraint(
            "rule_type IN ('vm_affinity', 'vm_anti_affinity', 'vm_to_host_should', 'vm_to_host_must')",
            name="rule_type_known",
        ),
    )

    op.create_table(
        "ha_failover_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("cluster_id", sa.Uuid(), sa.ForeignKey("clusters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("failed_node_id", sa.Uuid(), sa.ForeignKey("nodes.id"), nullable=False),
        sa.Column("fencing_state", sa.String(), server_default="pending", nullable=False),
        sa.Column("restarted_vm_ids_json", JSONB(), server_default="[]", nullable=False),
        sa.Column("skipped_vm_ids_json", JSONB(), server_default="[]", nullable=False),
        sa.Column("placements_json", JSONB(), server_default="{}", nullable=False),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("fencing_state IN ('pending', 'fenced', 'skipped', 'failed')", name="fencing_state_known"),
    )
    op.create_index("ix_ha_failover_events_cluster", "ha_failover_events", ["cluster_id", "created_at"])

    op.create_table(
        "drs_recommendations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("cluster_id", sa.Uuid(), sa.ForeignKey("clusters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("vm_id", sa.Uuid(), sa.ForeignKey("managed_vms.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_node_id", sa.Uuid(), sa.ForeignKey("nodes.id"), nullable=False),
        sa.Column("target_node_id", sa.Uuid(), sa.ForeignKey("nodes.id"), nullable=False),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column("imbalance_before", sa.Float(), server_default="0", nullable=False),
        sa.Column("imbalance_after", sa.Float(), server_default="0", nullable=False),
        sa.Column("status", sa.String(), server_default="proposed", nullable=False),
        sa.Column(
            "migration_id", sa.Uuid(), sa.ForeignKey("migration_operations.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('proposed', 'applied', 'dismissed')", name="status_known"),
    )
    op.create_index("ix_drs_recommendations_cluster", "drs_recommendations", ["cluster_id", "created_at"])


def _create_fault_tolerance() -> None:
    """
    Create experimental QEMU COLO fault tolerance pairing table.
    """
    op.create_table(
        "fault_tolerance_pairs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("vm_id", sa.Uuid(), sa.ForeignKey("managed_vms.id", ondelete="CASCADE"), nullable=False),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("cluster_id", sa.Uuid(), sa.ForeignKey("clusters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("primary_node_id", sa.Uuid(), sa.ForeignKey("nodes.id"), nullable=False),
        sa.Column("secondary_node_id", sa.Uuid(), sa.ForeignKey("nodes.id"), nullable=False),
        sa.Column("mode", sa.String(), server_default="colo_lockstep", nullable=False),
        sa.Column("checkpoint_interval_ms", sa.Integer(), server_default="250", nullable=False),
        sa.Column("replication_port", sa.Integer(), server_default="9000", nullable=False),
        sa.Column("state", sa.String(), server_default="syncing", nullable=False),
        sa.Column("error_message", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("vm_id", name="uq_fault_tolerance_vm"),
        sa.CheckConstraint("mode IN ('colo_lockstep')", name="mode_known"),
        sa.CheckConstraint(
            "state IN ('disabled', 'syncing', 'protected', 'degraded', 'failed_over')",
            name="state_known",
        ),
        sa.CheckConstraint("checkpoint_interval_ms BETWEEN 50 AND 10000", name="interval_range"),
    )
