"""
VM reconciliation drift state and multi-process console hardening columns.

Revision ID: 0012
Revises: 0011
"""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"

DRIFT_KINDS = "'POWER_MISMATCH', 'MISSING_DOMAIN', 'SIZE_MISMATCH', 'UNEXPECTED_DOMAIN'"


def upgrade() -> None:
    """
    Add VM drift columns on ``managed_vms`` and multi-process fields on ``console_sessions``.
    """
    op.add_column("managed_vms", sa.Column("drift_kind", sa.String(), nullable=True))
    op.add_column("managed_vms", sa.Column("drift_detected_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        "drift_kind_known",
        "managed_vms",
        f"drift_kind IS NULL OR drift_kind IN ({DRIFT_KINDS})",
    )

    op.add_column("console_sessions", sa.Column("grant_mac", sa.LargeBinary(), nullable=True))
    op.add_column("console_sessions", sa.Column("redeemed_by_backend_id", sa.Uuid(), nullable=True))


def downgrade() -> None:
    """
    Remove VM drift and multi-process console grant columns.
    """
    op.drop_column("console_sessions", "redeemed_by_backend_id")
    op.drop_column("console_sessions", "grant_mac")

    op.drop_constraint("ck_managed_vms_drift_kind_known", "managed_vms")
    op.drop_column("managed_vms", "drift_detected_at")
    op.drop_column("managed_vms", "drift_kind")
