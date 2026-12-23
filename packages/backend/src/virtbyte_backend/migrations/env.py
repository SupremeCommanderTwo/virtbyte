"""
Alembic environment: migrate through the connection the runner provides.
"""

from alembic import context
from sqlalchemy.engine import Connection

from virtbyte_backend.models import Base

target_metadata = Base.metadata


def run_migrations() -> None:
    """
    Apply the pending revisions inside one transaction.
    """
    connection: Connection = context.config.attributes["connection"]
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


run_migrations()
