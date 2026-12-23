"""
Shared FastAPI routers for backend extensions.
"""

from fastapi import APIRouter

__all__ = ["node_extensions_router", "project_extensions_router"]

node_extensions_router = APIRouter(prefix="/api/v1/nodes/{node_id}", tags=["extensions"])
project_extensions_router = APIRouter(prefix="/api/v1/projects/{project_id}", tags=["extensions"])
