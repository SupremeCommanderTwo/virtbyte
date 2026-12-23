"""
Database migrations: Alembic revisions run programmatically.
"""

from virtbyte_backend.migrations.runner import upgrade

__all__ = ["upgrade"]
