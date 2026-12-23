import type { LucideIcon } from "lucide-react";
import {
  Activity,
  BarChart3,
  Boxes,
  Clock,
  CloudUpload,
  Cpu,
  Disc3,
  FileCode2,
  FolderOpen,
  FolderTree,
  Globe,
  HardDrive,
  Image as ImageIcon,
  KeyRound,
  Layers,
  LayoutDashboard,
  Link2,
  ListChecks,
  Lock,
  Network,
  Radar,
  Receipt,
  Server,
  Shield,
  ShieldAlert,
  ShieldCheck,
  Sliders,
  Tags,
  UserCheck,
  Users,
  Workflow,
} from "lucide-react";
import type { MessageKey } from "@/lib/i18n";
import type { SectionId } from "./types";

interface SectionMeta {
  id: SectionId;
  labelKey: MessageKey;
  icon: LucideIcon;
  adminOnly?: boolean;
}

export interface NavFolder {
  key: string;
  labelKey: MessageKey;
  icon: LucideIcon;
  adminOnly?: boolean;
  defaultOpen?: boolean;
  children: NavEntry[];
}

export type NavEntry = SectionMeta | NavFolder;

export function isNavFolder(entry: NavEntry): entry is NavFolder {
  return "children" in entry;
}

export function flattenNavEntries(entries: readonly NavEntry[]): SectionMeta[] {
  const result: SectionMeta[] = [];
  for (const entry of entries) {
    if (isNavFolder(entry)) {
      result.push(...flattenNavEntries(entry.children));
    } else {
      result.push(entry);
    }
  }
  return result;
}

export function folderContainsSection(folder: NavFolder, section: SectionId): boolean {
  return folder.children.some((child) =>
    isNavFolder(child) ? folderContainsSection(child, section) : child.id === section
  );
}

export const NAV_GROUPS: { labelKey: MessageKey; adminOnly?: boolean; items: NavEntry[] }[] = [
  {
    labelKey: "nav.groups.compute",
    items: [
      { id: "overview", labelKey: "nav.sections.overview", icon: LayoutDashboard },
      { id: "workloads", labelKey: "nav.sections.workloads", icon: Server },
      { id: "folders", labelKey: "nav.sections.folders", icon: FolderTree },
      { id: "vapps", labelKey: "nav.sections.vapps", icon: Workflow },
      { id: "tags", labelKey: "nav.sections.tags", icon: Tags },
      {
        key: "compute-catalog",
        labelKey: "nav.folders.computeCatalog",
        icon: FolderOpen,
        defaultOpen: true,
        children: [
          { id: "images", labelKey: "nav.sections.images", icon: ImageIcon },
          { id: "templates", labelKey: "nav.sections.templates", icon: Boxes },
          { id: "content-libraries", labelKey: "nav.sections.content-libraries", icon: FolderOpen },
          { id: "customization-specs", labelKey: "nav.sections.customization-specs", icon: FileCode2 },
        ],
      },
      {
        key: "compute-logs",
        labelKey: "nav.folders.computeLogs",
        icon: ListChecks,
        children: [
          { id: "tasks", labelKey: "nav.sections.tasks", icon: ListChecks },
          { id: "activity", labelKey: "nav.sections.activity", icon: Activity },
        ],
      },
    ],
  },
  {
    labelKey: "nav.groups.storageNetwork",
    items: [
      { id: "disks", labelKey: "nav.sections.disks", icon: HardDrive },
      { id: "isos", labelKey: "nav.sections.isos", icon: Disc3 },
      {
        key: "project-networking",
        labelKey: "nav.folders.projectNetworking",
        icon: Network,
        defaultOpen: true,
        children: [
          { id: "networking", labelKey: "nav.sections.networking", icon: Network },
          { id: "vds", labelKey: "nav.sections.vds", icon: Layers },
          { id: "ipam", labelKey: "nav.sections.ipam", icon: Globe },
          { id: "security-groups", labelKey: "nav.sections.security-groups", icon: Shield },
        ],
      },
    ],
  },
  {
    labelKey: "nav.groups.operations",
    items: [
      {
        key: "ops-monitoring",
        labelKey: "nav.folders.opsMonitoring",
        icon: BarChart3,
        defaultOpen: true,
        children: [
          { id: "monitoring", labelKey: "nav.sections.monitoring", icon: BarChart3 },
          { id: "automation", labelKey: "nav.sections.automation", icon: Clock },
          { id: "profiles", labelKey: "nav.sections.profiles", icon: Sliders },
        ],
      },
      {
        key: "ops-secrets",
        labelKey: "nav.folders.opsSecrets",
        icon: KeyRound,
        children: [
          { id: "ssh-keys", labelKey: "nav.sections.ssh-keys", icon: KeyRound },
          { id: "snippets", labelKey: "nav.sections.snippets", icon: FileCode2 },
          { id: "api-tokens", labelKey: "nav.sections.api-tokens", icon: KeyRound, adminOnly: true },
        ],
      },
      {
        key: "ops-governance",
        labelKey: "nav.folders.opsGovernance",
        icon: ShieldCheck,
        children: [
          { id: "backup-targets", labelKey: "nav.sections.backup-targets", icon: CloudUpload },
          { id: "tenancy", labelKey: "nav.sections.tenancy", icon: Receipt },
          { id: "access-acls", labelKey: "nav.sections.access-acls", icon: ShieldCheck },
        ],
      },
    ],
  },
  {
    labelKey: "nav.groups.platform",
    adminOnly: true,
    items: [
      {
        key: "platform-infra",
        labelKey: "nav.folders.platformInfra",
        icon: Layers,
        adminOnly: true,
        defaultOpen: true,
        children: [
          { id: "clusters", labelKey: "nav.sections.clusters", icon: Layers, adminOnly: true },
          { id: "cluster-resilience", labelKey: "nav.sections.cluster-resilience", icon: ShieldCheck, adminOnly: true },
          { id: "host-compliance", labelKey: "nav.sections.host-compliance", icon: ShieldCheck, adminOnly: true },
          { id: "nodes", labelKey: "nav.sections.nodes", icon: Cpu, adminOnly: true },
          { id: "ha", labelKey: "nav.sections.ha", icon: ShieldCheck, adminOnly: true },
        ],
      },
      {
        key: "platform-fabric",
        labelKey: "nav.folders.platformFabric",
        icon: HardDrive,
        adminOnly: true,
        children: [
          { id: "storage", labelKey: "nav.sections.storage", icon: HardDrive, adminOnly: true },
          { id: "storage-policies", labelKey: "nav.sections.storage-policies", icon: ShieldCheck, adminOnly: true },
          { id: "bonds", labelKey: "nav.sections.bonds", icon: Link2, adminOnly: true },
        ],
      },
      {
        key: "platform-identity",
        labelKey: "nav.folders.platformIdentity",
        icon: UserCheck,
        adminOnly: true,
        defaultOpen: true,
        children: [
          { id: "users", labelKey: "nav.sections.users", icon: Users, adminOnly: true },
          { id: "identity-rbac", labelKey: "nav.sections.identity-rbac", icon: Shield, adminOnly: true },
          { id: "custom-roles", labelKey: "nav.sections.custom-roles", icon: KeyRound, adminOnly: true },
          { id: "kms-federation", labelKey: "nav.sections.kms-federation", icon: Lock, adminOnly: true },
        ],
      },
      {
        key: "platform-inventory",
        labelKey: "nav.folders.platformInventory",
        icon: Radar,
        adminOnly: true,
        children: [
          { id: "discovered-vms", labelKey: "nav.sections.discovered-vms", icon: Radar, adminOnly: true },
          { id: "events", labelKey: "nav.sections.events", icon: ShieldAlert, adminOnly: true },
        ],
      },
    ],
  },
];

export const SECTION_META: Record<SectionId, SectionMeta> = Object.fromEntries(
  NAV_GROUPS.flatMap((g) => flattenNavEntries(g.items)).map((item) => [item.id, item])
) as Record<SectionId, SectionMeta>;

export function pathForSection(section: SectionId): string {
  return section === "overview" ? "/" : `/${section}`;
}

export function parseSectionFromLocation(pathname: string, hash: string, admin: boolean): SectionId | null {
  const pathCandidate = pathname.replace(/^\/+|\/+$/g, "") as SectionId;
  if (pathCandidate) {
    const meta = SECTION_META[pathCandidate];
    if (!meta) return null;
    if (meta.adminOnly && !admin) return null;
    return pathCandidate;
  }

  const hashCandidate = hash.replace(/^#\/?/, "") as SectionId;
  if (hashCandidate) {
    const meta = SECTION_META[hashCandidate];
    if (!meta) return null;
    if (meta.adminOnly && !admin) return null;
    return hashCandidate;
  }

  return "overview";
}
