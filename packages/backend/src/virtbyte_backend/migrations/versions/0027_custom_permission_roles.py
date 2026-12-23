"""
Replace hardcoded project base roles with seeded custom roles and per-user membership permissions.

Revision ID: 0027
Revises: 0026
"""

import json

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from virtbyte_backend.domain.role_defaults import (
    DEFAULT_CUSTOM_ROLES,
    ROLE_OPERATOR_ID,
    ROLE_PROJECT_ADMIN_ID,
    ROLE_VIEWER_ID,
)

revision = "0027"
down_revision = "0026"


def upgrade() -> None:
    """
    Seed default custom roles, backfill ``project_memberships.role_id``, add ``permissions``, and drop base ``role``.
    """
    conn = op.get_bind()
    role_ids_by_name: dict[str, str] = {}
    for role_id, name, description, perms in DEFAULT_CUSTOM_ROLES:
        existing_id = conn.execute(sa.text("SELECT id FROM custom_roles WHERE name = :name"), {"name": name}).scalar()
        if existing_id is not None:
            role_ids_by_name[name] = str(existing_id)
            continue

        conn.execute(
            sa.text(
                "INSERT INTO custom_roles (id, name, description, permissions) "
                "VALUES (:id, :name, :description, CAST(:permissions AS jsonb)) "
                "ON CONFLICT (id) DO NOTHING"
            ),
            {
                "id": str(role_id),
                "name": name,
                "description": description,
                "permissions": json.dumps(list(perms)),
            },
        )
        role_ids_by_name[name] = str(role_id)

    op.add_column("project_memberships", sa.Column("role_id", sa.Uuid(), nullable=True))
    op.add_column(
        "project_memberships",
        sa.Column("permissions", postgresql.JSONB(), server_default="[]", nullable=False),
    )

    conn.execute(
        sa.text(
            "UPDATE project_memberships SET role_id = COALESCE("
            "custom_role_id, "
            "CASE role "
            "WHEN 'project-admin' THEN CAST(:admin_id AS uuid) "
            "WHEN 'operator' THEN CAST(:operator_id AS uuid) "
            "WHEN 'viewer' THEN CAST(:viewer_id AS uuid) "
            "ELSE NULL END)"
        ),
        {
            "admin_id": role_ids_by_name.get("Project Admin", str(ROLE_PROJECT_ADMIN_ID)),
            "operator_id": role_ids_by_name.get("Operator", str(ROLE_OPERATOR_ID)),
            "viewer_id": role_ids_by_name.get("Viewer", str(ROLE_VIEWER_ID)),
        },
    )

    op.create_foreign_key(
        None,
        "project_memberships",
        "custom_roles",
        ["role_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.drop_constraint("fk_project_memberships_custom_role_id_custom_roles", "project_memberships", type_="foreignkey")
    op.drop_constraint("ck_project_memberships_role_known", "project_memberships")
    op.drop_column("project_memberships", "custom_role_id")
    op.drop_column("project_memberships", "role")


def downgrade() -> None:
    """
    Restore legacy ``role`` and ``custom_role_id`` columns on ``project_memberships``.
    """
    op.add_column(
        "project_memberships",
        sa.Column("role", sa.String(), server_default="viewer", nullable=False),
    )
    op.add_column("project_memberships", sa.Column("custom_role_id", sa.Uuid(), nullable=True))

    conn = op.get_bind()
    conn.execute(
        sa.text(
            "UPDATE project_memberships SET "
            "custom_role_id = CASE WHEN role_id IN "
            "(CAST(:admin_id AS uuid), CAST(:operator_id AS uuid), CAST(:viewer_id AS uuid)) "
            "THEN NULL ELSE role_id END, "
            "role = CASE role_id "
            "WHEN CAST(:admin_id AS uuid) THEN 'project-admin' "
            "WHEN CAST(:operator_id AS uuid) THEN 'operator' "
            "ELSE 'viewer' END"
        ),
        {
            "admin_id": str(ROLE_PROJECT_ADMIN_ID),
            "operator_id": str(ROLE_OPERATOR_ID),
            "viewer_id": str(ROLE_VIEWER_ID),
        },
    )

    op.create_foreign_key(
        None,
        "project_memberships",
        "custom_roles",
        ["custom_role_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_check_constraint("role_known", "project_memberships", "role IN ('project-admin', 'operator', 'viewer')")
    op.drop_constraint("fk_project_memberships_role_id_custom_roles", "project_memberships", type_="foreignkey")
    op.drop_column("project_memberships", "permissions")
    op.drop_column("project_memberships", "role_id")
