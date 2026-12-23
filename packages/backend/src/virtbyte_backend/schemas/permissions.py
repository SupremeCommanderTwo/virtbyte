"""
Response models exposing the categorized RBAC permission catalog and role presets.
"""

from pydantic import BaseModel

__all__ = ["PermissionCatalogView", "PermissionDescriptorView", "RolePresetView"]


class PermissionDescriptorView(BaseModel):
    """
    Metadata describing one selectable permission key.
    """

    key: str
    label: str
    category: str
    description: str


class RolePresetView(BaseModel):
    """
    A recommended permission template for quick custom role creation.
    """

    key: str
    label: str
    description: str
    permissions: list[str]


class PermissionCatalogView(BaseModel):
    """
    Full categorized RBAC permission catalog and presets for role builders and object ACL forms.
    """

    permissions: list[PermissionDescriptorView]
    presets: list[RolePresetView]
