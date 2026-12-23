"""
Users, project memberships, browser sessions, pending logins and audit events.
"""

import uuid
from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, LargeBinary, String, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from virtbyte_backend.models.base import Base

__all__ = ["BrowserSession", "IdentityEvent", "IdentityUser", "OidcLogin", "ProjectMembership"]

SHA256_BYTES: Final[int] = 32


class IdentityUser(Base):
    """
    A person, known by the immutable ``(issuer, subject)`` pair of the provider or a local account.
    """

    __tablename__ = "identity_users"
    __table_args__ = (
        UniqueConstraint("issuer", "subject"),
        CheckConstraint("locale IS NULL OR locale IN ('en', 'ru', 'de', 'es', 'zh')", name="locale_known"),
        Index(
            "uq_identity_users_lower_username",
            text("lower(username)"),
            unique=True,
            postgresql_where=text("username IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    issuer: Mapped[str] = mapped_column(String)
    subject: Mapped[str] = mapped_column(String)
    display_name: Mapped[str] = mapped_column(String)
    username: Mapped[str | None] = mapped_column(String, default=None)
    email: Mapped[str | None] = mapped_column(String, default=None)
    full_name: Mapped[str | None] = mapped_column(String, default=None)
    job_title: Mapped[str | None] = mapped_column(String, default=None)
    avatar_url: Mapped[str | None] = mapped_column(String, default=None)
    bio: Mapped[str | None] = mapped_column(String, default=None)
    timezone: Mapped[str] = mapped_column(String, default="UTC", server_default="UTC")
    locale: Mapped[str | None] = mapped_column(String(8), default=None)
    password_hash: Mapped[str | None] = mapped_column(String, default=None)
    platform_admin: Mapped[bool] = mapped_column(default=False, server_default="false")
    disabled: Mapped[bool] = mapped_column(default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())


class ProjectMembership(Base):
    """
    The custom RBAC role, resource visibility scope, and direct user permissions in one project.
    """

    __tablename__ = "project_memberships"
    __table_args__ = (CheckConstraint("scope IN ('all', 'own')", name="scope_known"),)

    project_id: Mapped[UUID] = mapped_column(ForeignKey("projects.id"), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("identity_users.id"), primary_key=True)
    role_id: Mapped[UUID | None] = mapped_column(ForeignKey("custom_roles.id", ondelete="SET NULL"), default=None)
    scope: Mapped[str] = mapped_column(String, default="all", server_default="all")
    permissions: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default="[]")


class BrowserSession(Base):
    """
    A signed-in browser, identified by the SHA-256 of its random cookie.
    """

    __tablename__ = "browser_sessions"
    __table_args__ = (
        CheckConstraint(f"octet_length(token_hash) = {SHA256_BYTES}", name="hash_size"),
        Index("ix_browser_sessions_expiry", "expires_at"),
    )

    token_hash: Mapped[bytes] = mapped_column(LargeBinary, primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("identity_users.id"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class OidcLogin(Base):
    """
    A sign-in that started and has not finished; consumed once by the callback.
    """

    __tablename__ = "oidc_logins"
    __table_args__ = (
        CheckConstraint(f"octet_length(state_hash) = {SHA256_BYTES}", name="state_size"),
        CheckConstraint(f"octet_length(browser_hash) = {SHA256_BYTES}", name="browser_size"),
        Index("ix_oidc_logins_expiry", "expires_at"),
    )

    state_hash: Mapped[bytes] = mapped_column(LargeBinary, primary_key=True)
    browser_hash: Mapped[bytes] = mapped_column(LargeBinary)
    nonce: Mapped[str] = mapped_column(String)
    pkce_verifier: Mapped[str] = mapped_column(String)
    provider_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("identity_providers.id", ondelete="CASCADE"), default=None
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class IdentityEvent(Base):
    """
    An immutable audit record of a change to identities or memberships.
    """

    __tablename__ = "identity_events"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid.uuid7)
    actor: Mapped[str] = mapped_column(String)
    action: Mapped[str] = mapped_column(String)
    user_id: Mapped[UUID | None] = mapped_column(ForeignKey("identity_users.id"), default=None)
    project_id: Mapped[UUID | None] = mapped_column(ForeignKey("projects.id"), default=None)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.clock_timestamp())
