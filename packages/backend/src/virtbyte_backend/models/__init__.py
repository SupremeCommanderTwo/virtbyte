"""
The ORM models. Importing this package registers every table on ``Base``.
"""

from virtbyte_backend.models.advanced_vsphere import (
    DiskEncryptionBinding,
    DpmRecommendation,
    FederationSite,
    HostPowerState,
    KmsKey,
    ProactiveHealthEvent,
)
from virtbyte_backend.models.backups import BackupSchedule, VmBackup
from virtbyte_backend.models.base import Base
from virtbyte_backend.models.clusters import DEFAULT_CLUSTER_ID, Cluster
from virtbyte_backend.models.compute import (
    ComputeEvent,
    ComputeIdempotency,
    ConsoleSession,
    ManagedVm,
    OperationTask,
    TaskStep,
    VmSnapshot,
)
from virtbyte_backend.models.enrollment import Enrollment, ManagementAudit
from virtbyte_backend.models.enterprise import (
    BillingRate,
    CustomRole,
    IdentityProvider,
    ObjectPermission,
    UsageSample,
    UserQuota,
)
from virtbyte_backend.models.extensions import BackupTarget, CloudInitSnippet, HostDeviceReservation, SshKeyVault
from virtbyte_backend.models.host_ops import HostPatchRun
from virtbyte_backend.models.identity import BrowserSession, IdentityEvent, IdentityUser, OidcLogin, ProjectMembership
from virtbyte_backend.models.inventory import DiscoveredVm, InfrastructureEvent
from virtbyte_backend.models.libraries import ContentLibrary, ContentLibraryItem, CustomizationSpec
from virtbyte_backend.models.networking import HostBond, IpAllocation, SecurityGroup, VirtualNetwork
from virtbyte_backend.models.nodes import Node
from virtbyte_backend.models.operations_ha import (
    AlarmEvent,
    AlarmRule,
    ApiToken,
    BackendReplica,
    HaLease,
    MetricSample,
    ResourceProfile,
    ScheduledTask,
)
from virtbyte_backend.models.projects import DEFAULT_PROJECT_ID, Project
from virtbyte_backend.models.resilience import (
    AffinityRule,
    ClusterResiliencePolicy,
    DrsRecommendation,
    FaultTolerancePair,
    HaFailoverEvent,
    MigrationOperation,
    ResourcePool,
)
from virtbyte_backend.models.storage import (
    DiskAttachment,
    ImageVersion,
    Network,
    NetworkPort,
    RetainedDiskFence,
    RetentionReceipt,
    StoragePool,
    TemplateRequest,
    VirtualDisk,
    VmTemplate,
)
from virtbyte_backend.models.storage_clusters import (
    DatastoreCluster,
    DatastoreClusterMember,
    SdrsRecommendation,
    StorageAffinityRule,
)
from virtbyte_backend.models.storage_ops import (
    IsoImage,
    ManagedStoragePool,
    OvaExport,
    PlatformSetting,
    StoragePolicy,
)
from virtbyte_backend.models.vds import DistributedPortGroup, DistributedSwitch, DistributedSwitchHostState
from virtbyte_backend.models.vsphere import (
    FolderItem,
    HostComplianceProfile,
    HostRemediationRun,
    InventoryFolder,
    Tag,
    TagAssignment,
    TagCategory,
    Vapp,
    VappMember,
)

__all__ = [
    "DEFAULT_CLUSTER_ID",
    "DEFAULT_PROJECT_ID",
    "AffinityRule",
    "AlarmEvent",
    "AlarmRule",
    "ApiToken",
    "BackendReplica",
    "BackupSchedule",
    "BackupTarget",
    "Base",
    "BillingRate",
    "BrowserSession",
    "CloudInitSnippet",
    "Cluster",
    "ClusterResiliencePolicy",
    "ComputeEvent",
    "ComputeIdempotency",
    "ConsoleSession",
    "ContentLibrary",
    "ContentLibraryItem",
    "CustomRole",
    "CustomizationSpec",
    "DatastoreCluster",
    "DatastoreClusterMember",
    "DiscoveredVm",
    "DiskAttachment",
    "DiskEncryptionBinding",
    "DistributedPortGroup",
    "DistributedSwitch",
    "DistributedSwitchHostState",
    "DpmRecommendation",
    "DrsRecommendation",
    "Enrollment",
    "FaultTolerancePair",
    "FederationSite",
    "FolderItem",
    "HaFailoverEvent",
    "HaLease",
    "HostBond",
    "HostComplianceProfile",
    "HostDeviceReservation",
    "HostPatchRun",
    "HostPowerState",
    "HostRemediationRun",
    "IdentityEvent",
    "IdentityProvider",
    "IdentityUser",
    "ImageVersion",
    "InfrastructureEvent",
    "InventoryFolder",
    "IpAllocation",
    "IsoImage",
    "KmsKey",
    "ManagedStoragePool",
    "ManagedVm",
    "ManagementAudit",
    "MetricSample",
    "MigrationOperation",
    "Network",
    "NetworkPort",
    "Node",
    "ObjectPermission",
    "OidcLogin",
    "OperationTask",
    "OvaExport",
    "PlatformSetting",
    "ProactiveHealthEvent",
    "Project",
    "ProjectMembership",
    "ResourcePool",
    "ResourceProfile",
    "RetainedDiskFence",
    "RetentionReceipt",
    "ScheduledTask",
    "SdrsRecommendation",
    "SecurityGroup",
    "SshKeyVault",
    "StorageAffinityRule",
    "StoragePolicy",
    "StoragePool",
    "Tag",
    "TagAssignment",
    "TagCategory",
    "TaskStep",
    "TemplateRequest",
    "UsageSample",
    "UserQuota",
    "Vapp",
    "VappMember",
    "VirtualDisk",
    "VirtualNetwork",
    "VmBackup",
    "VmSnapshot",
    "VmTemplate",
]
