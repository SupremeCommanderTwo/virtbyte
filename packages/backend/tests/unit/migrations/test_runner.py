"""
The migration runner and the baseline revision.
"""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from virtbyte_backend.db import Database
from virtbyte_backend.models import DEFAULT_PROJECT_ID

DUPLICATE_PROJECT = "INSERT INTO projects (id, name) VALUES (gen_random_uuid(), 'DEFAULT')"


async def test_the_baseline_creates_the_default_project(database_url: str) -> None:
    database = Database(database_url)

    async with database.transaction() as session:
        rows = (await session.execute(text("SELECT id, name FROM projects"))).all()
    await database.dispose()

    assert [(row.id, row.name) for row in rows] == [(DEFAULT_PROJECT_ID, "Default")]


async def test_project_names_are_unique_ignoring_case(database_url: str) -> None:
    database = Database(database_url)

    with pytest.raises(IntegrityError, match="uq_projects_lower_name"):
        async with database.transaction() as session:
            await session.execute(text(DUPLICATE_PROJECT))
    await database.dispose()
