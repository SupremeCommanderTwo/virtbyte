"""
Add project membership access scopes/custom roles, resource ownership columns, and expanded object ACL kinds.

Revision ID: 0023
Revises: 0022
"""

import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"

OWNER_TABLES: tuple[str, ...] = (
    "managed_vms",
    "virtual_disks",
    "network_ports",
    "ip_allocations",
    "security_groups",
    "vm_templates",
    "image_versions",
    "iso_images",
    "vm_backups",
    "backup_schedules",
)

OWNER_INDEXED_TABLES: tuple[tuple[str, str], ...] = (
    ("ix_managed_vms_owner", "managed_vms"),
    ("ix_virtual_disks_owner", "virtual_disks"),
    ("ix_ip_allocations_owner", "ip_allocations"),
    ("ix_security_groups_owner", "security_groups"),
)

PREVIOUS_KINDS = "'vm', 'pool', 'network', 'template', 'backup'"
NEXT_KINDS = "'vm', 'disk', 'pool', 'network', 'ip_allocation', 'security_group', 'template', 'image', 'iso', 'backup'"


def upgrade() -> None:
    """
    Add membership scopes/custom roles, ``owner_user_id`` FKs, and expand object ACL resource kinds.
    """
    op.add_column("project_memberships", sa.Column("scope", sa.String(), server_default="all", nullable=False))
    op.add_column("project_memberships", sa.Column("custom_role_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        None,
        "project_memberships",
        "custom_roles",
        ["custom_role_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_check_constraint("scope_known", "project_memberships", "scope IN ('all', 'own')")

    op.drop_constraint("ck_object_permissions_resource_kind_known", "object_permissions")
    op.create_check_constraint("resource_kind_known", "object_permissions", f"resource_kind IN ({NEXT_KINDS})")

    for table in OWNER_TABLES:
        op.add_column(table, sa.Column("owner_user_id", sa.Uuid(), nullable=True))
        op.create_foreign_key(
            None,
            table,
            "identity_users",
            ["owner_user_id"],
            ["id"],
            ondelete="SET NULL",
        )

    for index_name, table in OWNER_INDEXED_TABLES:
        op.create_index(index_name, table, ["project_id", "owner_user_id"])


def downgrade() -> None:
    """
    Remove ownership columns, membership scopes/custom roles, and revert object ACL resource kinds.
    """
    for index_name, table in reversed(OWNER_INDEXED_TABLES):
        op.drop_index(index_name, table_name=table)

    for table in reversed(OWNER_TABLES):
        op.drop_constraint(f"fk_{table}_owner_user_id_identity_users", table, type_="foreignkey")
        op.drop_column(table, "owner_user_id")

    op.drop_constraint("ck_object_permissions_resource_kind_known", "object_permissions")
    op.create_check_constraint("resource_kind_known", "object_permissions", f"resource_kind IN ({PREVIOUS_KINDS})")

    op.drop_constraint("ck_project_memberships_scope_known", "project_memberships")
    op.drop_constraint("fk_project_memberships_custom_role_id_custom_roles", "project_memberships", type_="foreignkey")
    op.drop_column("project_memberships", "custom_role_id")
    op.drop_column("project_memberships", "scope")
