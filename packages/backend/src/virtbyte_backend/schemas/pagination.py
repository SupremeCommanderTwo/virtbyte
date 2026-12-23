"""
Shared cursor pagination query parameters and response models.
"""

from typing import Self
from uuid import UUID

from pydantic import BaseModel, Field

from virtbyte_backend.domain.list_queries import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, MAX_PROJECT_PAGE_SIZE

__all__ = [
    "BackwardPage",
    "BackwardPageParams",
    "ForwardPage",
    "ForwardPageParams",
    "Identified",
    "PageParams",
    "ProjectPageParams",
]


class PageParams(BaseModel):
    """
    Validated page size shared by cursor-based API queries.
    """

    limit: int = Field(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE)

    @property
    def fetch_limit(self) -> int:
        """
        Include one additional record to detect a following page.
        """
        return self.limit + 1


class ForwardPageParams(PageParams):
    """
    Parameters for ascending UUID cursor traversal.
    """

    after: UUID | None = None


class BackwardPageParams(PageParams):
    """
    Parameters for descending UUID cursor traversal.
    """

    before: UUID | None = None


class ProjectPageParams(ForwardPageParams):
    """
    Project listing retains its larger supported page size.
    """

    limit: int = Field(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PROJECT_PAGE_SIZE)


class Identified(BaseModel):
    """
    A record addressable by a UUID cursor.
    """

    id: UUID


class ForwardPage[T: Identified](BaseModel):
    """
    A page traversed in ascending UUID order.
    """

    items: list[T]
    next_after: UUID | None

    @classmethod
    def from_items(cls, items: list[T], limit: int) -> Self:
        """
        Trim the lookahead record and return a cursor only when more records exist.

        :param items: ordered records, including any lookahead record.
        :param limit: requested number of records.
        """
        page, cursor = _page_items(items, limit)
        return cls(items=page, next_after=cursor)


class BackwardPage[T: Identified](BaseModel):
    """
    A page traversed in descending UUID order.
    """

    items: list[T]
    next_before: UUID | None

    @classmethod
    def from_items(cls, items: list[T], limit: int) -> Self:
        """
        Trim the lookahead record and return a cursor only when more records exist.

        :param items: ordered records, including any lookahead record.
        :param limit: requested number of records.
        """
        page, cursor = _page_items(items, limit)
        return cls(items=page, next_before=cursor)


def _page_items[T: Identified](items: list[T], limit: int) -> tuple[list[T], UUID | None]:
    """
    Split the lookahead record from the page and find its continuation cursor.

    :param items: ordered records, including any lookahead record.
    :param limit: requested number of records.
    """
    if len(items) <= limit:
        return items, None

    return items[:limit], items[limit - 1].id
