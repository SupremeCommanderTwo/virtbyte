"""
Canonical RBAC permission catalog, category descriptors, role capability bundles, and presets.
"""

from dataclasses import dataclass
from enum import StrEnum

__all__ = [
    "OPERATE_CAPABILITIES",
    "OPERATOR_PROJECT_PERMISSIONS",
    "OWNER_OPERATOR_PERMISSIONS",
    "PERMISSION_CATALOG",
    "PERMISSION_DESCRIPTORS",
    "VIEWER_PROJECT_PERMISSIONS",
    "InventoryVisibility",
    "PermissionDescriptor",
]


class InventoryVisibility(StrEnum):
    """
    Shared infrastructure inventory available to project members with qualifying grants.
    """

    NETWORK = "network"
    STORAGE_POOL = "storage pool"


@dataclass(frozen=True, slots=True)
class PermissionDescriptor:
    """
    Catalog metadata and shared inventory privileges for one platform RBAC permission.
    """

    key: str
    label: str
    category: str
    description: str
    inventory_visibility: tuple[InventoryVisibility, ...] = ()


PERMISSION_DESCRIPTORS: tuple[PermissionDescriptor, ...] = (
    # Compute & VM lifecycle
    PermissionDescriptor(
        "vm.view",
        "View VMs",
        "Compute",
        "List VMs, view hardware details, tasks, and guest events",
    ),
    PermissionDescriptor(
        "vm.provision",
        "Provision & clone VMs",
        "Compute",
        "Place, schedule, and clone new virtual machines",
        inventory_visibility=(InventoryVisibility.NETWORK, InventoryVisibility.STORAGE_POOL),
    ),
    PermissionDescriptor(
        "vm.adopt",
        "Adopt guests",
        "Compute",
        "Bring unmanaged discovered hypervisor guests under project control",
        inventory_visibility=(InventoryVisibility.NETWORK, InventoryVisibility.STORAGE_POOL),
    ),
    PermissionDescriptor(
        "vm.operate",
        "Power control",
        "Compute",
        "Start and gracefully shut down virtual machines",
    ),
    PermissionDescriptor(
        "vm.force_stop",
        "Force stop VMs",
        "Compute",
        "Cut guest power immediately when graceful ACPI shutdown hangs",
    ),
    PermissionDescriptor(
        "vm.configure",
        "Configure & hot-plug",
        "Compute",
        "Rename VMs, edit hardware profiles, and hot-plug vCPU, memory, or NICs",
    ),
    PermissionDescriptor(
        "vm.console",
        "Console & screen",
        "Compute",
        "Open interactive VNC, SPICE, or serial consoles and capture screen previews",
    ),
    PermissionDescriptor(
        "vm.snapshot",
        "Manage snapshots",
        "Compute",
        "List, create, revert, and delete VM snapshots",
    ),
    PermissionDescriptor(
        "vm.backup",
        "Manage backups",
        "Compute",
        "Export, restore, schedule, and delete checksummed VM backups",
    ),
    PermissionDescriptor(
        "vm.migrate",
        "Migrate, HA & FT",
        "Compute",
        "Live-migrate guests across hosts and manage HA, DRS, and Fault Tolerance",
    ),
    PermissionDescriptor(
        "vm.guest_agent",
        "Guest agent & passthrough",
        "Compute",
        "Freeze/thaw guest filesystems, inject SSH keys, reset passwords, and attach host devices",
    ),
    PermissionDescriptor(
        "vm.delete",
        "Delete VMs & cleanup",
        "Compute",
        "Delete stopped VMs and permanently purge retained disks",
    ),
    # Storage & Media
    PermissionDescriptor(
        "disk.view",
        "View virtual disks",
        "Storage & Media",
        "List virtual disks and inspect attachable retained volumes",
        inventory_visibility=(InventoryVisibility.STORAGE_POOL,),
    ),
    PermissionDescriptor(
        "disk.manage",
        "Manage disks",
        "Storage & Media",
        "Attach, detach, resize, and move virtual disks across storage pools",
        inventory_visibility=(InventoryVisibility.STORAGE_POOL,),
    ),
    PermissionDescriptor(
        "storage.view",
        "View storage infrastructure",
        "Storage & Media",
        "Inspect storage pools, volumes, and storage placement policies",
        inventory_visibility=(InventoryVisibility.STORAGE_POOL,),
    ),
    PermissionDescriptor(
        "storage.manage",
        "Manage pools & volumes",
        "Storage & Media",
        "Create, refresh, and delete managed storage pools, volumes, and policies",
        inventory_visibility=(InventoryVisibility.STORAGE_POOL,),
    ),
    PermissionDescriptor(
        "image.manage",
        "Manage OS images & OVA",
        "Storage & Media",
        "Upload, publish, import, and export guest OS images and OVA bundles",
    ),
    PermissionDescriptor(
        "template.manage",
        "Manage VM templates",
        "Storage & Media",
        "Create and maintain reusable VM sizing and hardware templates",
    ),
    PermissionDescriptor(
        "iso.manage",
        "Manage ISO media",
        "Storage & Media",
        "Upload, mount, eject, and delete ISO installation images",
    ),
    # Networking
    PermissionDescriptor(
        "network.view",
        "View networking",
        "Networking",
        "Inspect virtual networks, IPAM leases, floating IPs, and security groups",
        inventory_visibility=(InventoryVisibility.NETWORK,),
    ),
    PermissionDescriptor(
        "network.manage",
        "Manage IPAM & floating IPs",
        "Networking",
        "Reserve IPv4 IPAM leases, release allocations, and bind floating IPs",
        inventory_visibility=(InventoryVisibility.NETWORK,),
    ),
    PermissionDescriptor(
        "security_group.manage",
        "Manage firewall & NIC security",
        "Networking",
        "Create, delete, sync firewall security groups, and enforce port MAC/IP rules",
        inventory_visibility=(InventoryVisibility.NETWORK,),
    ),
    PermissionDescriptor(
        "host_network.manage",
        "Manage host bridges & bonds",
        "Networking",
        "Create and delete host virtual networks and Linux link aggregation bonds",
        inventory_visibility=(InventoryVisibility.NETWORK,),
    ),
    # Access & Governance
    PermissionDescriptor(
        "acl.share",
        "Share resource ACLs",
        "Access & Governance",
        "Grant and revoke per-object ACL permissions on project or owned resources",
    ),
    PermissionDescriptor(
        "ownership.transfer",
        "Transfer ownership",
        "Access & Governance",
        "Reassign resource ownership of VMs, disks, and networking objects",
    ),
    PermissionDescriptor(
        "member.manage",
        "Manage project members",
        "Access & Governance",
        "Assign member roles, access scopes, and direct user permissions inside a project",
    ),
    # Monitoring & Automation
    PermissionDescriptor(
        "monitoring.view",
        "View metrics & alarms",
        "Monitoring & Automation",
        "Query VM/host metrics, threshold alarm rules, logs, and capacity forecasts",
    ),
    PermissionDescriptor(
        "monitoring.manage",
        "Manage threshold alarms",
        "Monitoring & Automation",
        "Create, mute, acknowledge, and delete monitoring alarm rules",
    ),
    PermissionDescriptor(
        "automation.view",
        "View automation & profiles",
        "Monitoring & Automation",
        "Inspect scheduled jobs, reusable resource profiles, and API token metadata",
    ),
    PermissionDescriptor(
        "automation.manage",
        "Manage automation & tokens",
        "Monitoring & Automation",
        "Create, trigger, and delete cron schedules, resource profiles, and API tokens",
    ),
    # Platform & Tenancy
    PermissionDescriptor(
        "cluster.manage",
        "Manage clusters & hosts",
        "Platform & Tenancy",
        "Administer clusters, enrolled hosts, maintenance mode, and patching",
    ),
    PermissionDescriptor(
        "identity.manage",
        "Manage identity & roles",
        "Platform & Tenancy",
        "Administer user accounts, federated IdPs, memberships, and custom RBAC roles",
    ),
    PermissionDescriptor(
        "audit.export",
        "Export audit trails",
        "Platform & Tenancy",
        "Query and download chronological compute, identity, and management audit CSV/JSON",
    ),
    PermissionDescriptor(
        "tenancy.view",
        "View quotas & showback",
        "Platform & Tenancy",
        "Inspect project resource metering and calculated showback statements",
    ),
    PermissionDescriptor(
        "tenancy.manage",
        "Manage quotas & billing",
        "Platform & Tenancy",
        "Update project compute/storage quotas and configure chargeback rates",
    ),
)

PERMISSION_CATALOG: tuple[str, ...] = tuple(item.key for item in PERMISSION_DESCRIPTORS)

VIEWER_PROJECT_PERMISSIONS: frozenset[str] = frozenset(
    {
        "vm.view",
        "disk.view",
        "storage.view",
        "network.view",
        "monitoring.view",
        "automation.view",
        "tenancy.view",
    }
)

OPERATOR_PROJECT_PERMISSIONS: frozenset[str] = VIEWER_PROJECT_PERMISSIONS | frozenset(
    {
        "vm.operate",
        "vm.provision",
        "vm.console",
        "vm.snapshot",
        "vm.backup",
        "disk.manage",
        "storage.manage",
        "network.manage",
        "security_group.manage",
    }
)

OWNER_OPERATOR_PERMISSIONS: frozenset[str] = OPERATOR_PROJECT_PERMISSIONS | frozenset(
    {
        "vm.force_stop",
        "vm.configure",
        "vm.guest_agent",
        "vm.delete",
        "acl.share",
        "ownership.transfer",
    }
)

OPERATE_CAPABILITIES: frozenset[str] = frozenset(
    {
        "vm.operate",
        "vm.provision",
        "vm.adopt",
        "vm.force_stop",
        "vm.configure",
        "vm.console",
        "vm.snapshot",
        "vm.backup",
        "vm.migrate",
        "vm.guest_agent",
        "vm.delete",
        "disk.manage",
        "storage.manage",
        "image.manage",
        "template.manage",
        "iso.manage",
        "network.manage",
        "security_group.manage",
        "host_network.manage",
        "acl.share",
        "ownership.transfer",
        "member.manage",
        "monitoring.manage",
        "automation.manage",
    }
)
