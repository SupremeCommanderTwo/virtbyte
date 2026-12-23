"""
Pure domain tree helpers for nested vSphere inventory folders (paths, descendants, cycle guards).
"""

from collections.abc import Mapping, Sequence
from uuid import UUID

__all__ = ["descendant_folder_ids", "folder_path_map", "validate_folder_move"]


def validate_folder_move(folder_id: UUID, new_parent_id: UUID | None, parent_by_id: Mapping[UUID, UUID | None]) -> None:
    """
    Ensure moving ``folder_id`` under ``new_parent_id`` does not introduce an ancestry cycle.

    :param folder_id: folder being moved.
    :param new_parent_id: destination parent folder UUID, or ``None`` for project root.
    :param parent_by_id: map of every folder UUID to its parent UUID.
    :raises ValueError: if moving into itself, an unknown parent, or any descendant.
    """
    if new_parent_id is None:
        return

    if new_parent_id == folder_id:
        raise ValueError("cannot move a folder into itself")

    if new_parent_id not in parent_by_id:
        raise ValueError("destination parent folder does not exist")

    cursor: UUID | None = new_parent_id
    visited: set[UUID] = set()
    # layout-while: Walk dynamically linked parents until the root or cycle guard.
    while cursor is not None:
        if cursor == folder_id:
            raise ValueError("cannot move a folder inside one of its own subfolders")

        if cursor in visited:
            break

        visited.add(cursor)
        cursor = parent_by_id.get(cursor)


def descendant_folder_ids(root_id: UUID, parent_by_id: Mapping[UUID, UUID | None]) -> set[UUID]:
    """
    Return ``root_id`` together with all transitive child folder UUIDs.

    :param root_id: root folder UUID to expand.
    :param parent_by_id: map of folder UUID to parent UUID.
    :return: ``root_id`` together with all transitive child folder UUIDs.
    """
    children_map: dict[UUID | None, list[UUID]] = {}
    for folder_id, parent_id in parent_by_id.items():
        children_map.setdefault(parent_id, []).append(folder_id)

    result: set[UUID] = set()
    stack = [root_id]
    # layout-while: Traverse the dynamically growing descendant stack.
    while stack:
        current = stack.pop()
        if current in result:
            continue

        result.add(current)
        stack.extend(children_map.get(current, ()))

    return result


def folder_path_map(folders: Sequence[tuple[UUID, UUID | None, str]]) -> dict[UUID, str]:
    """
    Compute breadcrumb display paths such as ``Production / Payments`` keyed by folder UUID.

    :param folders: tuples of ``(folder_id, parent_id, name)``.
    :return: Breadcrumb display paths such as ``Production / Payments`` keyed by folder UUID.
    """
    by_id = {fid: (parent, name) for fid, parent, name in folders}
    paths: dict[UUID, str] = {}

    for fid in by_id:
        parts: list[str] = []
        cursor: UUID | None = fid
        seen: set[UUID] = set()
        # layout-while: Follow ancestors until the root or a previously visited node.
        while cursor is not None and cursor in by_id and cursor not in seen:
            seen.add(cursor)
            parent, name = by_id[cursor]
            parts.append(name)
            cursor = parent

        paths[fid] = " / ".join(reversed(parts))

    return paths
