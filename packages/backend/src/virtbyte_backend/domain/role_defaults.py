"""
Default seeded custom RBAC roles and recommended permission presets for role creation UIs.
"""

from dataclasses import dataclass
from uuid import UUID

from virtbyte_backend.domain.permissions import (
    OPERATOR_PROJECT_PERMISSIONS,
    PERMISSION_CATALOG,
    VIEWER_PROJECT_PERMISSIONS,
)

__all__ = [
    "DEFAULT_CUSTOM_ROLES",
    "ROLE_OPERATOR_ID",
    "ROLE_PRESETS",
    "ROLE_PROJECT_ADMIN_ID",
    "ROLE_VIEWER_ID",
    "RolePreset",
]

ROLE_PROJECT_ADMIN_ID = UUID("01900000-0000-7000-8000-000000000201")
ROLE_OPERATOR_ID = UUID("01900000-0000-7000-8000-000000000202")
ROLE_VIEWER_ID = UUID("01900000-0000-7000-8000-000000000203")


@dataclass(frozen=True, slots=True)
class RolePreset:
    """
    Curated permission template for common custom RBAC role profiles.
    """

    key: str
    label: str
    description: str
    permissions: tuple[str, ...]


ROLE_PRESETS: tuple[RolePreset, ...] = (
    RolePreset(
        "self-service-dev",
        "Self-Service Developer",
        "Provision, operate, console, snapshot, configure, and delete own VMs with IPAM",
        (
            "vm.view",
            "vm.provision",
            "vm.operate",
            "vm.force_stop",
            "vm.configure",
            "vm.console",
            "vm.snapshot",
            "vm.delete",
            "disk.view",
            "disk.manage",
            "network.view",
            "network.manage",
            "acl.share",
            "tenancy.view",
        ),
    ),
    RolePreset(
        "console-support",
        "Console & L1 Support",
        "View VM telemetry/status, access interactive consoles, and gracefully restart guests",
        ("vm.view", "vm.operate", "vm.console", "vm.guest_agent", "monitoring.view", "disk.view"),
    ),
    RolePreset(
        "backup-dr",
        "Backup & DR Operator",
        "Manage VM snapshots, encrypted backups, replication, and schedules",
        ("vm.view", "vm.snapshot", "vm.backup", "disk.view", "monitoring.view", "automation.view", "automation.manage"),
    ),
    RolePreset(
        "storage-media",
        "Storage & Media Admin",
        "Administer disks, storage pools, policies, OS images, templates, and ISO libraries",
        (
            "vm.view",
            "disk.view",
            "disk.manage",
            "storage.view",
            "storage.manage",
            "image.manage",
            "template.manage",
            "iso.manage",
        ),
    ),
    RolePreset(
        "network-security",
        "Network & Security Admin",
        "Administer IPAM leases, floating IPs, firewall security groups, and port hardening",
        ("vm.view", "network.view", "network.manage", "security_group.manage", "host_network.manage"),
    ),
    RolePreset(
        "auditor",
        "Security & Tenancy Auditor",
        "Read-only visibility across workloads, metrics, quotas, showback, and audit CSV/JSON exports",
        (
            "vm.view",
            "disk.view",
            "storage.view",
            "network.view",
            "monitoring.view",
            "automation.view",
            "tenancy.view",
            "audit.export",
        ),
    ),
)

DEFAULT_CUSTOM_ROLES: tuple[tuple[UUID, str, str, tuple[str, ...]], ...] = (
    (
        ROLE_PROJECT_ADMIN_ID,
        "Project Admin",
        "Full administrative control over all resources, members, and quotas in assigned projects",
        PERMISSION_CATALOG,
    ),
    (
        ROLE_OPERATOR_ID,
        "Operator",
        "Create, operate, console, snapshot, back up, and manage project disks, pools, and networks",
        tuple(sorted(OPERATOR_PROJECT_PERMISSIONS)),
    ),
    (
        ROLE_VIEWER_ID,
        "Viewer",
        "Read-only visibility into project VMs, storage, networking, monitoring, and showback",
        tuple(sorted(VIEWER_PROJECT_PERMISSIONS)),
    ),
)
