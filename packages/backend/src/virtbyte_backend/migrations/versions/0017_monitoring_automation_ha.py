"""
Monitoring metrics & alarms (Slice 23), automation schedules/profiles/API tokens (Slice 24),
and control-plane HA leases/replicas (Slice 28).

Revision ID: 0017
Revises: 0016
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0017"
down_revision = "0016"


def upgrade() -> None:
    """
    Create Slice 23, 24 and 28 database tables and indexes.
    """
    _create_monitoring_tables()
    _create_automation_tables()
    _create_ha_tables()


def downgrade() -> None:
    """
    Drop Slice 28, 24 and 23 tables cleanly.
    """
    op.drop_table("backend_replicas")
    op.drop_table("ha_leases")

    op.drop_table("api_tokens")
    op.drop_table("resource_profiles")
    op.drop_index("ix_scheduled_tasks_due", table_name="scheduled_tasks")
    op.drop_table("scheduled_tasks")

    op.drop_index("ix_alarm_events_rule_time", table_name="alarm_events")
    op.drop_table("alarm_events")
    op.drop_table("alarm_rules")
    op.drop_index("ix_metric_samples_target_time", table_name="metric_samples")
    op.drop_table("metric_samples")


def _create_monitoring_tables() -> None:
    """
    Create ``metric_samples``, ``alarm_rules`` and ``alarm_events``.
    """
    op.create_table(
        "metric_samples",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("target_kind", sa.String(), nullable=False),
        sa.Column("target_id", sa.Uuid(), nullable=False),
        sa.Column("sampled_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.Column("cpu_percent", sa.Float(), server_default="0", nullable=False),
        sa.Column("memory_used_bytes", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("memory_total_bytes", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("disk_read_bytes", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("disk_write_bytes", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("net_rx_bytes", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("net_tx_bytes", sa.BigInteger(), server_default="0", nullable=False),
        sa.CheckConstraint("target_kind IN ('node', 'vm')", name="target_kind_known"),
    )
    op.create_index("ix_metric_samples_target_time", "metric_samples", ["target_kind", "target_id", "sampled_at"])

    op.create_table(
        "alarm_rules",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("target_kind", sa.String(), nullable=False),
        sa.Column("target_id", sa.Uuid(), nullable=True),
        sa.Column("metric", sa.String(), nullable=False),
        sa.Column("operator", sa.String(), nullable=False),
        sa.Column("threshold", sa.Float(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("webhook_url", sa.String(), nullable=True),
        sa.Column("notify_email", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        sa.CheckConstraint("target_kind IN ('node', 'vm')", name="target_kind_known"),
        sa.CheckConstraint(
            "metric IN ('cpu_percent', 'memory_percent', 'disk_bytes', 'net_bytes')", name="metric_known"
        ),
        sa.CheckConstraint("operator IN ('gt', 'gte', 'lt', 'lte')", name="operator_known"),
    )

    op.create_table(
        "alarm_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("rule_id", sa.Uuid(), sa.ForeignKey("alarm_rules.id", ondelete="CASCADE"), nullable=False),
        sa.Column("target_kind", sa.String(), nullable=False),
        sa.Column("target_id", sa.Uuid(), nullable=False),
        sa.Column("observed_value", sa.Float(), nullable=False),
        sa.Column("threshold", sa.Float(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("notification_status", sa.String(), server_default="none", nullable=False),
        sa.Column("message", sa.String(), nullable=False),
        sa.Column("triggered_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("target_kind IN ('node', 'vm')", name="target_kind_known"),
        sa.CheckConstraint("state IN ('FIRING', 'RESOLVED')", name="state_known"),
    )
    op.create_index("ix_alarm_events_rule_time", "alarm_events", ["rule_id", "triggered_at"])


def _create_automation_tables() -> None:
    """
    Create ``scheduled_tasks``, ``resource_profiles`` and ``api_tokens``.
    """
    op.create_table(
        "scheduled_tasks",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("vm_id", sa.Uuid(), nullable=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("cron_expr", sa.String(), nullable=False),
        sa.Column("payload", JSONB(), server_default="{}", nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_status", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        sa.CheckConstraint(
            "action IN ('start', 'shutdown', 'snapshot', 'backup', 'sample_usage')", name="action_known"
        ),
    )
    op.create_index("ix_scheduled_tasks_due", "scheduled_tasks", ["enabled", "next_run_at"])

    op.create_table(
        "resource_profiles",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("name", sa.String(), unique=True, nullable=False),
        sa.Column("description", sa.String(), server_default="", nullable=False),
        sa.Column("spec", JSONB(), server_default="{}", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.CheckConstraint("kind IN ('vm', 'host')", name="kind_known"),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
    )

    op.create_table(
        "api_tokens",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), unique=True, nullable=False),
        sa.Column("token_prefix", sa.String(), nullable=False),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("identity_users.id", ondelete="CASCADE"), nullable=True),
        sa.Column("platform_admin", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("scopes", JSONB(), server_default="[]", nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.CheckConstraint("octet_length(token_hash) = 32", name="hash_size"),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
    )


def _create_ha_tables() -> None:
    """
    Create ``ha_leases`` and ``backend_replicas``.
    """
    op.create_table(
        "ha_leases",
        sa.Column("role", sa.String(), primary_key=True),
        sa.Column("leader_id", sa.Uuid(), nullable=False),
        sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("heartbeat_count", sa.BigInteger(), server_default="1", nullable=False),
    )

    op.create_table(
        "backend_replicas",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("hostname", sa.String(), nullable=False),
        sa.Column("version", sa.String(), server_default="0.1.0", nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.Column(
            "last_heartbeat_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False
        ),
    )
