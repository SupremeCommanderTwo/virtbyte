"""
Literal text search across repository columns.
"""

from uuid import UUID

from sqlalchemy import ColumnElement, String, cast, false, or_
from sqlalchemy.orm import InstrumentedAttribute

__all__ = ["contains_text"]


def contains_text(
    search: str, *columns: InstrumentedAttribute[str] | InstrumentedAttribute[UUID]
) -> ColumnElement[bool]:
    """
    Match ``search`` literally and ignoring case in any of the supplied columns.

    :param search: non-empty literal search text.
    :param columns: the columns to look in; non-text columns are compared as text.
    """
    return or_(false(), *(cast(column, String).icontains(search, autoescape=True) for column in columns))
