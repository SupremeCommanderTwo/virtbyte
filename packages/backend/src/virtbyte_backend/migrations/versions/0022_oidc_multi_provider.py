"""
Support OIDC identity providers (Keycloak, AD FS, generic OIDC) and bind pending OIDC logins to their provider.

Revision ID: 0022
Revises: 0021
"""

import sqlalchemy as sa
from alembic import op

revision = "0022"
down_revision = "0021"


def upgrade() -> None:
    """
    Allow ``oidc`` in ``identity_providers.kind`` and add ``provider_id`` on ``oidc_logins``.
    """
    op.drop_constraint("kind_known", "identity_providers", type_="check")
    op.create_check_constraint("kind_known", "identity_providers", "kind IN ('ldap', 'saml', 'oidc')")

    op.add_column("oidc_logins", sa.Column("provider_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        None,
        "oidc_logins",
        "identity_providers",
        ["provider_id"],
        ["id"],
        ondelete="CASCADE",
    )


def downgrade() -> None:
    """
    Revert multi-provider OIDC columns and constraint changes.
    """
    op.drop_constraint(
        "fk_oidc_logins_provider_id_identity_providers",
        "oidc_logins",
        type_="foreignkey",
    )
    op.drop_column("oidc_logins", "provider_id")

    op.drop_constraint("kind_known", "identity_providers", type_="check")
    op.create_check_constraint("kind_known", "identity_providers", "kind IN ('ldap', 'saml')")
