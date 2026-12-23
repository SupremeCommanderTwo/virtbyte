"""
Add Proactive HA / DPM policy fields & tables plus KMS disk encryption & multi-site federation tables.

Revision ID: 0031
Revises: 0030
"""

import sqlalchemy as sa
from alembic import op

revision = "0031"
down_revision = "0030"


def upgrade() -> None:
    """
    Extend ``cluster_resilience_policies`` and add Proactive HA, DPM, KMS, and Federation tables.
    """
    for _col_name, col in (
        (
            "proactive_ha_enabled",
            sa.Column("proactive_ha_enabled", sa.Boolean(), server_default="false", nullable=False),
        ),
        ("proactive_ha_mode", sa.Column("proactive_ha_mode", sa.String(), server_default="evacuate", nullable=False)),
        ("dpm_enabled", sa.Column("dpm_enabled", sa.Boolean(), server_default="false", nullable=False)),
        ("dpm_mode", sa.Column("dpm_mode", sa.String(), server_default="manual", nullable=False)),
        ("dpm_min_active_hosts", sa.Column("dpm_min_active_hosts", sa.Integer(), server_default="1", nullable=False)),
        (
            "dpm_utilization_low_percent",
            sa.Column("dpm_utilization_low_percent", sa.Integer(), server_default="25", nullable=False),
        ),
        (
            "dpm_utilization_high_percent",
            sa.Column("dpm_utilization_high_percent", sa.Integer(), server_default="75", nullable=False),
        ),
    ):
        op.add_column("cluster_resilience_policies", col)

    for cname, expr in (
        ("proactive_ha_mode_known", "proactive_ha_mode IN ('quarantine', 'evacuate')"),
        ("dpm_mode_known", "dpm_mode IN ('manual', 'automated')"),
        ("dpm_min_hosts_range", "dpm_min_active_hosts BETWEEN 1 AND 64"),
        ("dpm_low_range", "dpm_utilization_low_percent BETWEEN 5 AND 70"),
        ("dpm_high_range", "dpm_utilization_high_percent BETWEEN 50 AND 95"),
    ):
        op.create_check_constraint(cname, "cluster_resilience_policies", expr)

    op.create_table(
        "host_power_states",
        sa.Column("node_id", sa.Uuid(), sa.ForeignKey("nodes.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("power_state", sa.String(), server_default="active", nullable=False),
        sa.Column("wake_mac", sa.String(), nullable=True),
        sa.Column("last_reason", sa.String(), nullable=True),
        sa.Column(
            "last_transition_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False
        ),
        sa.CheckConstraint("power_state IN ('active', 'standby', 'waking', 'powering_off')", name="power_state_known"),
    )

    op.create_table(
        "dpm_recommendations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("cluster_id", sa.Uuid(), sa.ForeignKey("clusters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("node_id", sa.Uuid(), sa.ForeignKey("nodes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("status", sa.String(), server_default="PENDING", nullable=False),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column("cluster_load_percent", sa.Integer(), server_default="0", nullable=False),
        sa.Column("migrations_planned", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("action IN ('enter_standby', 'wake_host')", name="action_known"),
        sa.CheckConstraint("status IN ('PENDING', 'APPLIED', 'DISMISSED')", name="status_known"),
    )
    op.create_index("ix_dpm_recommendations_cluster", "dpm_recommendations", ["cluster_id", "created_at"])

    op.create_table(
        "proactive_health_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("cluster_id", sa.Uuid(), sa.ForeignKey("clusters.id", ondelete="CASCADE"), nullable=False),
        sa.Column("node_id", sa.Uuid(), sa.ForeignKey("nodes.id", ondelete="CASCADE"), nullable=False),
        sa.Column("signal_source", sa.String(), nullable=False),
        sa.Column("severity", sa.String(), nullable=False),
        sa.Column("summary", sa.String(), nullable=False),
        sa.Column("action_taken", sa.String(), server_default="none", nullable=False),
        sa.Column("evacuated_vms", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.CheckConstraint(
            "signal_source IN ('agent_smart', 'agent_memory', 'host_error', 'manual')",
            name="signal_source_known",
        ),
        sa.CheckConstraint("severity IN ('warning', 'critical')", name="severity_known"),
        sa.CheckConstraint("action_taken IN ('none', 'quarantined', 'evacuated')", name="action_taken_known"),
    )
    op.create_index("ix_proactive_health_events_cluster", "proactive_health_events", ["cluster_id", "created_at"])

    op.create_table(
        "kms_keys",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("provider", sa.String(), server_default="local_kms", nullable=False),
        sa.Column("key_alias", sa.String(), nullable=False),
        sa.Column("cipher", sa.String(), server_default="aes-256-xts", nullable=False),
        sa.Column("wrapped_dek_b64", sa.String(), nullable=False),
        sa.Column("key_fingerprint", sa.String(), nullable=False),
        sa.Column("libvirt_secret_uuid", sa.Uuid(), nullable=False),
        sa.Column("active", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("name", name="uq_kms_keys_name"),
        sa.UniqueConstraint("libvirt_secret_uuid", name="uq_kms_keys_secret_uuid"),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        sa.CheckConstraint("provider IN ('local_kms', 'kmip', 'vault')", name="provider_known"),
    )

    op.create_table(
        "disk_encryption_bindings",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("disk_id", sa.Uuid(), sa.ForeignKey("virtual_disks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kms_key_id", sa.Uuid(), sa.ForeignKey("kms_keys.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("format", sa.String(), server_default="luks", nullable=False),
        sa.Column("cipher", sa.String(), server_default="aes-256-xts", nullable=False),
        sa.Column("synced_nodes", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.UniqueConstraint("disk_id", name="uq_disk_encryption_disk"),
        sa.CheckConstraint("format IN ('qcow', 'luks', 'luks2')", name="format_known"),
    )
    op.create_index("ix_disk_encryption_project", "disk_encryption_bindings", ["project_id"])

    op.create_table(
        "federation_sites",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("role", sa.String(), server_default="secondary", nullable=False),
        sa.Column("region", sa.String(), nullable=False),
        sa.Column("api_url", sa.String(), nullable=False),
        sa.Column("is_self", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("status", sa.String(), server_default="ONLINE", nullable=False),
        sa.Column("sync_lag_seconds", sa.Integer(), server_default="0", nullable=False),
        sa.Column("cluster_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("vm_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.UniqueConstraint("name", name="uq_federation_sites_name"),
        sa.CheckConstraint("length(name) BETWEEN 1 AND 128", name="name_length"),
        sa.CheckConstraint("role IN ('primary', 'secondary', 'witness')", name="role_known"),
        sa.CheckConstraint("status IN ('ONLINE', 'DEGRADED', 'OFFLINE', 'STANDBY')", name="status_known"),
    )


def downgrade() -> None:
    """
    Revert Proactive HA, DPM, KMS, and Federation schema additions.
    """
    op.drop_table("federation_sites")
    op.drop_table("disk_encryption_bindings")
    op.drop_table("kms_keys")

    op.drop_table("proactive_health_events")
    op.drop_table("dpm_recommendations")
    op.drop_table("host_power_states")

    for cname in (
        "dpm_high_range",
        "dpm_low_range",
        "dpm_min_hosts_range",
        "dpm_mode_known",
        "proactive_ha_mode_known",
    ):
        op.drop_constraint(cname, "cluster_resilience_policies", type_="check")

    for col_name in (
        "dpm_utilization_high_percent",
        "dpm_utilization_low_percent",
        "dpm_min_active_hosts",
        "dpm_mode",
        "dpm_enabled",
        "proactive_ha_mode",
        "proactive_ha_enabled",
    ):
        op.drop_column("cluster_resilience_policies", col_name)
