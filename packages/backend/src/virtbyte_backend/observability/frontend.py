"""
Serve the built frontend from the backend, so the browser stays on one origin.
"""

from pathlib import Path
from typing import Final

from fastapi import FastAPI, HTTPException, status
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

__all__ = ["mount_frontend"]

API_PREFIXES: Final[tuple[str, ...]] = ("api/", "auth/", "metrics", "healthz", "readyz")


def mount_frontend(app: FastAPI, directory: Path) -> None:
    """
    Serve ``directory`` and fall back to its ``index.html`` for client-side routes.

    API paths are never answered with the page, so a mistyped endpoint is a real 404.

    :param app: the application.
    :param directory: the built frontend output, which holds ``index.html``.
    """
    root = directory.resolve()
    index = root / "index.html"
    if not index.is_file():
        raise FileNotFoundError(f"{index} does not exist; build the frontend first")

    for prefix, folder in (("/assets", "assets"), ("/_next", "_next")):
        bundle = root / folder
        if bundle.is_dir():
            app.mount(prefix, StaticFiles(directory=bundle), name=folder)

    @app.get("/{path:path}", include_in_schema=False)
    async def page(path: str) -> FileResponse:
        """
        Return a static file, or the single-page app for any other route.

        :param path: the request path without the leading slash.
        :raises HTTPException: 404 for API paths.
        :return: A static file, or the single-page app for any other route.
        """
        if path.startswith(API_PREFIXES):
            raise HTTPException(status.HTTP_404_NOT_FOUND)

        candidate = (root / path).resolve()
        is_safe_file = bool(path) and candidate.is_file() and candidate.is_relative_to(root)
        if is_safe_file:
            return FileResponse(candidate)

        return FileResponse(index)
