"""
Runtime restoration for persisted platform settings such as backend image storage.
"""

import os
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import State

from virtbyte_backend.domain.clock import Clock
from virtbyte_backend.errors import InvalidRequestError
from virtbyte_backend.integrations.image_store import ImageStore, StoreError
from virtbyte_backend.integrations.image_tool import (
    ImageTool,
    missing_sandbox_tools,
    resolve_sandbox_mode,
)
from virtbyte_backend.repositories.storage_ops import StorageOpsRepository
from virtbyte_backend.settings import BackendSettings
from virtbyte_backend.workers.images import ImageWorker, ImageWorkerOptions

__all__ = [
    "build_image_tool",
    "is_image_sandbox_ready",
    "open_image_store_for_config",
    "restore_db_image_store",
]


def build_image_tool(settings: BackendSettings) -> tuple[ImageTool | None, list[str]]:
    """
    Build an ``ImageTool`` for the configured sandbox mode, or return missing tool paths.

    :param settings: backend configuration specifying sandbox mode and binary paths.
    :return: An ``ImageTool`` for the configured sandbox mode, or return missing tool paths.
    """
    mode = resolve_sandbox_mode(settings.image_sandbox_mode)
    missing = missing_sandbox_tools(
        mode,
        bubblewrap=settings.bubblewrap_path,
        qemu_img=settings.qemu_img_path,
        prlimit=settings.prlimit_path,
    )
    if missing:
        return None, missing

    tool = ImageTool(
        qemu_img=settings.qemu_img_path,
        bubblewrap=settings.bubblewrap_path,
        prlimit=settings.prlimit_path,
        timeout=settings.image_tool_timeout_seconds,
        sandbox_mode=mode,
    )
    return tool, []


def is_image_sandbox_ready(settings: BackendSettings) -> bool:
    """
    Return whether the required image validation sandbox binaries are present.

    :param settings: backend configuration specifying sandbox mode and binary paths.
    :return: Whether the required image validation sandbox binaries are present.
    """
    _, missing = build_image_tool(settings)
    return not missing


def open_image_store_for_config(raw_path: str) -> ImageStore:
    """
    Validate and create a private ``ImageStore``, translating OS errors into ``InvalidRequestError``.

    :param raw_path: absolute directory path string supplied by an administrator.
    :raises InvalidRequestError: if the path does not exist, lacks permissions, or is unsafe.
    """
    cleaned = raw_path.strip()
    try:
        return ImageStore(Path(cleaned))
    except StoreError as error:
        raise InvalidRequestError(str(error)) from error
    except FileNotFoundError as error:
        msg = (
            f"Directory or parent directory does not exist inside the backend environment: {cleaned}. "
            "If running in Docker, bind-mount the host path into the backend container "
            "or use a mounted writable directory."
        )
        raise InvalidRequestError(msg) from error
    except PermissionError as error:
        msg = (
            f"Permission denied accessing {cleaned} as backend UID {os.getuid()} "
            "(directory must be writable and mode 0700)."
        )
        raise InvalidRequestError(msg) from error
    except OSError as error:
        raise InvalidRequestError(f"Cannot use {cleaned} for image storage: {error.strerror or error}") from error


async def restore_db_image_store(state: State, settings: BackendSettings, clock: Clock, *, workers: bool) -> None:
    """
    Initialize ``state.image_store`` from ``platform_settings['image_dir']`` when env is unset.

    :param state: FastAPI application state.
    :param settings: validated backend configuration.
    :param clock: clock source.
    :param workers: whether background workers are enabled.
    """
    if state.image_store is not None:
        return

    try:
        async with state.database.transaction() as session:
            row = await StorageOpsRepository(session).get_setting("image_dir")
    except SQLAlchemyError:
        return

    if row is None or not row.value:
        return

    try:
        store = ImageStore(Path(row.value))
    except StoreError:
        return

    state.image_store = store
    if state.engine is not None:
        state.engine.set_store(store)

    tool, _ = build_image_tool(settings)
    if workers and tool is not None:
        state.image_worker = ImageWorker(
            state.database, store, tool, ImageWorkerOptions(clock, settings.task_interval_seconds)
        )
