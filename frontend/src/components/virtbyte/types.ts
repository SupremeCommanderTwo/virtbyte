import type { ProjectRoleView } from "@/api/types";

export type SectionId =
  | "overview"
  | "workloads"
  | "folders"
  | "vapps"
  | "tags"
  | "images"
  | "templates"
  | "content-libraries"
  | "customization-specs"
  | "disks"
  | "isos"
  | "networking"
  | "vds"
  | "ipam"
  | "security-groups"
  | "tasks"
  | "activity"
  | "monitoring"
  | "automation"
  | "profiles"
  | "api-tokens"
  | "ssh-keys"
  | "snippets"
  | "backup-targets"
  | "tenancy"
  | "access-acls"
  | "clusters"
  | "cluster-resilience"
  | "host-compliance"
  | "nodes"
  | "storage"
  | "storage-policies"
  | "bonds"
  | "discovered-vms"
  | "events"
  | "users"
  | "identity-rbac"
  | "custom-roles"
  | "kms-federation"
  | "ha";

export interface Viewer {
  userId: string | null;
  username: string | null;
  email: string | null;
  avatarUrl: string | null;
  name: string;
  admin: boolean;
  projectRoles: ProjectRoleView[];
  mode: string;
  canSignOut: boolean;
}
