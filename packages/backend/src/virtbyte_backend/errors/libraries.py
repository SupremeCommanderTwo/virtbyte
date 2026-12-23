"""
Errors for Content Libraries, catalog feed synchronization, and OS Customization Specifications.
"""

__all__ = [
    "ERRORS",
    "ContentLibraryConflictError",
    "ContentLibraryItemNotFoundError",
    "ContentLibraryNotFoundError",
    "ContentLibrarySyncError",
    "CustomizationSpecConflictError",
    "CustomizationSpecNotFoundError",
]


class ContentLibraryNotFoundError(Exception):
    """
    A requested content library does not exist in this project.
    """


class ContentLibraryConflictError(Exception):
    """
    A content library name or operation conflicts with existing resources.
    """


class ContentLibraryItemNotFoundError(Exception):
    """
    A requested content library item does not exist.
    """


class ContentLibrarySyncError(Exception):
    """
    Synchronizing or importing an item from a subscribed feed failed.
    """


class CustomizationSpecNotFoundError(Exception):
    """
    A requested OS customization specification does not exist in this project.
    """


class CustomizationSpecConflictError(Exception):
    """
    A customization specification name or configuration conflicts with existing resources.
    """


ERRORS: dict[type[Exception], tuple[int, str | None]] = {
    ContentLibraryNotFoundError: (404, "content library not found"),
    ContentLibraryItemNotFoundError: (404, "content library item not found"),
    ContentLibraryConflictError: (409, None),
    ContentLibrarySyncError: (422, None),
    CustomizationSpecNotFoundError: (404, "customization specification not found"),
    CustomizationSpecConflictError: (409, None),
}
