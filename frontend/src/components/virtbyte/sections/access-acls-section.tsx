"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import { ArrowRightLeft, KeyRound, Loader2, Plus, ShieldCheck, Trash2, Users } from "lucide-react";
import type { ObjectPermissionView, PermissionDescriptorView, ProjectMemberView } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useToast } from "@/hooks/use-toast";
import type { MessageKey } from "@/lib/i18n";
import { isValidUuid } from "@/lib/format";
import { useDisks, useManagedVms } from "@/queries/compute";
import { useCustomRoles, useGrantObjectAcl, useObjectAcls, usePermissionCatalog, useRevokeObjectAcl } from "@/queries/enterprise";
import { useImages } from "@/queries/images";
import { useIpAllocations, useSecurityGroups } from "@/queries/networking";
import { useProjectMembers, useRemoveProjectMember, useTransferOwnership, useUpdateProjectMember } from "@/queries/projects";
import { useUsers } from "@/queries/session";
import { useNetworks, usePools } from "@/queries/storage";
import { useIsos } from "@/queries/storage-ops";
import { useTemplates } from "@/queries/templates";
import { CopyButton } from "../copy-button";
import { QueryErrorState } from "@/components/virtbyte/query-error-state";
import { EmptyState } from "../empty-state";
import { Field } from "../form-bits";
import { useI18n } from "../i18n-provider";
import { getFallbackPermissions, PermissionChecklist } from "../permission-picker";
import { SectionHeader } from "../section-header";

type ResourceKind =
  | "vm"
  | "disk"
  | "ip_allocation"
  | "security_group"
  | "template"
  | "image"
  | "iso"
  | "pool"
  | "network"
  | "backup";

type OwnedResourceKind =
  | "vm"
  | "disk"
  | "ip_allocation"
  | "security_group"
  | "template"
  | "image"
  | "iso"
  | "backup";

const RESOURCE_KIND_KEYS: readonly { value: ResourceKind; labelKey: MessageKey }[] = [
  { value: "vm", labelKey: "opsSecurity.accessAcls.kindVm" },
  { value: "disk", labelKey: "opsSecurity.accessAcls.kindDisk" },
  { value: "ip_allocation", labelKey: "opsSecurity.accessAcls.kindIpAllocation" },
  { value: "security_group", labelKey: "opsSecurity.accessAcls.kindSecurityGroup" },
  { value: "template", labelKey: "opsSecurity.accessAcls.kindTemplate" },
  { value: "image", labelKey: "opsSecurity.accessAcls.kindImage" },
  { value: "iso", labelKey: "opsSecurity.accessAcls.kindIso" },
  { value: "pool", labelKey: "opsSecurity.accessAcls.kindPool" },
  { value: "network", labelKey: "opsSecurity.accessAcls.kindNetwork" },
  { value: "backup", labelKey: "opsSecurity.accessAcls.kindBackup" },
];

const OWNED_RESOURCE_KIND_KEYS: readonly { value: OwnedResourceKind; labelKey: MessageKey }[] =
  RESOURCE_KIND_KEYS.filter(
    (k): k is { value: OwnedResourceKind; labelKey: MessageKey } => k.value !== "pool" && k.value !== "network"
  );

const DEFAULT_PERMISSION_CATALOG: readonly string[] = [
  "vm.view",
  "vm.operate",
  "vm.provision",
  "vm.configure",
  "vm.snapshot",
  "vm.backup",
  "vm.delete",
  "storage.manage",
  "network.manage",
  "identity.manage",
  "tenancy.view",
  "tenancy.manage",
];

function roleSummary(
  admin: boolean,
  activeRoleName: string | null,
  effectiveCount: number,
  t: (key: MessageKey, params?: Record<string, string | number>) => string
): { label: string; badgeVariant: "default" | "secondary" | "outline"; summary: string } {
  if (admin) {
    return {
      label: t("opsSecurity.accessAcls.rolePlatformAdmin"),
      badgeVariant: "default",
      summary: t("opsSecurity.accessAcls.rolePlatformAdminSummary"),
    };
  }
  if (effectiveCount > 0) {
    return {
      label: activeRoleName ?? t("opsSecurity.accessAcls.roleCustomPermissions"),
      badgeVariant: "secondary",
      summary: t("opsSecurity.accessAcls.roleEffectiveSummary", { count: effectiveCount }),
    };
  }
  return {
    label: t("opsSecurity.accessAcls.roleNoPermissions"),
    badgeVariant: "outline",
    summary: t("opsSecurity.accessAcls.roleNoPermissionsSummary"),
  };
}

export function AccessAclsSection({
  projectId,
  projectName,
  currentUserId,
  admin,
  activeRoleName = null,
  activeScope = "all",
  activeDirectPermissions = [],
  activeEffectivePermissions = [],
}: {
  projectId: string;
  projectName: string;
  currentUserId: string | null;
  admin: boolean;
  activeRoleName?: string | null;
  activeScope?: "all" | "own";
  activeDirectPermissions?: readonly string[];
  activeEffectivePermissions?: readonly string[];
}) {
  const { t, locale, formatAge } = useI18n();
  const { toast } = useToast();
  const [kindFilter, setKindFilter] = React.useState<"all" | ResourceKind>("all");
  const [grantOpen, setGrantOpen] = React.useState(false);
  const [transferOpen, setTransferOpen] = React.useState(false);
  const [editingMember, setEditingMember] = React.useState<ProjectMemberView | null>(null);

  const isProjectAdmin = admin || activeEffectivePermissions.includes("member.manage");
  const aclsQuery = useObjectAcls(projectId, kindFilter === "all" ? undefined : { resourceKind: kindFilter });
  const rolesQuery = useCustomRoles();
  const catalogQuery = usePermissionCatalog();
  const membersQuery = useProjectMembers(projectId);
  const usersQuery = useUsers({ enabled: admin });
  const vmsQuery = useManagedVms(projectId);
  const disksQuery = useDisks(projectId);
  const ipsQuery = useIpAllocations(projectId);
  const sgQuery = useSecurityGroups(projectId);
  const templatesQuery = useTemplates(projectId);
  const imagesQuery = useImages(projectId);
  const isosQuery = useIsos(projectId);
  const poolsQuery = usePools({ enabled: admin });
  const networksQuery = useNetworks({ enabled: admin });
  const revokeAcl = useRevokeObjectAcl(projectId);
  const updateMember = useUpdateProjectMember(projectId);
  const removeMember = useRemoveProjectMember(projectId);

  const roleInfo = roleSummary(admin, activeRoleName, activeEffectivePermissions.length, t);
  const acls = aclsQuery.data ?? [];
  const roles = rolesQuery.data ?? [];
  const members = membersQuery.data ?? [];
  const platformUsers = usersQuery.data ?? [];

  const canManageAnyOwnedResource =
    isProjectAdmin ||
    Boolean(
      currentUserId &&
        ((vmsQuery.data ?? []).some((vm) => vm.owner_user_id === currentUserId) ||
          (disksQuery.data ?? []).some((disk) => disk.owner_user_id === currentUserId) ||
          (ipsQuery.data ?? []).some((ip) => ip.owner_user_id === currentUserId) ||
          (sgQuery.data ?? []).some((sg) => sg.owner_user_id === currentUserId))
    );

  const selectableSubjects = React.useMemo(() => {
    const map = new Map<string, { id: string; display_name: string; username: string | null }>();
    for (const m of members) {
      map.set(m.user_id, { id: m.user_id, display_name: m.display_name, username: m.username });
    }
    for (const u of platformUsers) {
      if (u.id) map.set(u.id, { id: u.id, display_name: u.display_name, username: u.username });
    }
    return Array.from(map.values());
  }, [members, platformUsers]);

  const userById = React.useMemo(
    () => new Map(selectableSubjects.map((u) => [u.id, u])),
    [selectableSubjects]
  );
  const roleById = React.useMemo(() => new Map(roles.map((r) => [r.id, r])), [roles]);

  const resourceNameMap = React.useMemo(() => {
    const map = new Map<string, string>();
    for (const vm of vmsQuery.data ?? []) {
      map.set(`vm:${vm.id}`, vm.display_name || vm.name);
    }
    for (const disk of disksQuery.data ?? []) {
      map.set(`disk:${disk.id}`, disk.volume_name);
    }
    for (const ip of ipsQuery.data ?? []) {
      map.set(`ip_allocation:${ip.id}`, ip.ip_address);
    }
    for (const sg of sgQuery.data ?? []) {
      map.set(`security_group:${sg.id}`, sg.name);
    }
    for (const tpl of templatesQuery.data ?? []) {
      map.set(`template:${tpl.id}`, tpl.name);
    }
    for (const img of imagesQuery.data ?? []) {
      map.set(`image:${img.id}`, img.name);
    }
    for (const iso of isosQuery.data ?? []) {
      map.set(`iso:${iso.id}`, iso.name);
    }
    for (const pool of poolsQuery.data ?? []) {
      map.set(`pool:${pool.id}`, pool.name);
    }
    for (const net of networksQuery.data ?? []) {
      map.set(`network:${net.id}`, net.name);
    }
    return map;
  }, [
    disksQuery.data,
    imagesQuery.data,
    ipsQuery.data,
    isosQuery.data,
    networksQuery.data,
    poolsQuery.data,
    sgQuery.data,
    templatesQuery.data,
    vmsQuery.data,
  ]);

  const permissionCatalog = React.useMemo<PermissionDescriptorView[]>(() => {
    const descriptors = catalogQuery.data?.permissions;
    if (descriptors && descriptors.length > 0) {
      return descriptors;
    }
    const keys = roles[0]?.available_catalog?.length ? roles[0].available_catalog : [...DEFAULT_PERMISSION_CATALOG];
    return keys.map((key) => ({
      key,
      label: key,
      category: key.split(".")[0] || "general",
      description: t("opsSecurity.accessAcls.grantPermissionDesc", { key }),
    }));
  }, [catalogQuery.data?.permissions, roles, t]);

  const resourceOptionsByKind: Record<ResourceKind, { id: string; label: string }[]> = React.useMemo(
    () => ({
      vm: (vmsQuery.data ?? []).map((vm) => ({ id: vm.id, label: `${vm.display_name} (${vm.name})` })),
      disk: (disksQuery.data ?? []).map((disk) => ({ id: disk.id, label: `${disk.volume_name} (${disk.vm_name})` })),
      ip_allocation: (ipsQuery.data ?? []).map((ip) => ({ id: ip.id, label: ip.ip_address })),
      security_group: (sgQuery.data ?? []).map((sg) => ({ id: sg.id, label: sg.name })),
      template: (templatesQuery.data ?? []).map((tpl) => ({ id: tpl.id, label: tpl.name })),
      image: (imagesQuery.data ?? []).map((img) => ({ id: img.id, label: img.name })),
      iso: (isosQuery.data ?? []).map((iso) => ({ id: iso.id, label: iso.name })),
      pool: (poolsQuery.data ?? []).map((pool) => ({ id: pool.id, label: `${pool.name} (${pool.node_name})` })),
      network: (networksQuery.data ?? []).map((net) => ({ id: net.id, label: `${net.name} (${net.node_name})` })),
      backup: [],
    }),
    [
      disksQuery.data,
      imagesQuery.data,
      ipsQuery.data,
      isosQuery.data,
      networksQuery.data,
      poolsQuery.data,
      sgQuery.data,
      templatesQuery.data,
      vmsQuery.data,
    ]
  );

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.security")}
        title={t("nav.sections.access-acls")}
        description={t("sections.descriptions.access-acls")}
        actions={
          canManageAnyOwnedResource ? (
            <div className="flex flex-wrap items-center gap-2">
              <Button variant="outline" size="sm" onClick={() => setTransferOpen(true)} className="gap-1.5">
                <ArrowRightLeft className="size-4" aria-hidden="true" />
                {t("opsSecurity.accessAcls.transferOwnership")}
              </Button>
              <Button size="sm" onClick={() => setGrantOpen(true)} className="gap-1.5">
                <Plus className="size-4" aria-hidden="true" />
                {t("opsSecurity.accessAcls.grantObjectAcl")}
              </Button>
            </div>
          ) : null
        }
      />

      <Card>
        <CardHeader className="flex flex-col gap-3 border-b pb-4 sm:flex-row sm:items-center sm:justify-between">
          <div className="space-y-1">
            <CardTitle className="flex items-center gap-2 text-base">
              <ShieldCheck className="size-4 text-primary" aria-hidden="true" />
              {t("opsSecurity.accessAcls.yourAccessTitle", {
                project: projectName || t("opsSecurity.accessAcls.thisProject"),
              })}
            </CardTitle>
            <CardDescription>{roleInfo.summary}</CardDescription>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant={roleInfo.badgeVariant} data-testid="effective-project-role">
              {roleInfo.label}
            </Badge>
            <Badge variant={activeScope === "own" ? "secondary" : "outline"} data-testid="effective-project-scope">
              {activeScope === "own" ? t("opsSecurity.accessAcls.scopeOwnDesc") : t("opsSecurity.accessAcls.scopeAll")}
            </Badge>
            {activeDirectPermissions.length > 0 ? (
              <Badge variant="outline" className="font-mono text-xs">
                {t("opsSecurity.accessAcls.directPermsBadge", { count: activeDirectPermissions.length })}
              </Badge>
            ) : null}
          </div>
        </CardHeader>
      </Card>

      <Card>
        <CardHeader className="border-b pb-4">
          <CardTitle className="flex items-center gap-2">
            <Users className="size-4 text-primary" aria-hidden="true" />
            {t("opsSecurity.accessAcls.membersTitle", { count: members.length })}
          </CardTitle>
          <CardDescription>{t("opsSecurity.accessAcls.membersDesc")}</CardDescription>
        </CardHeader>
        <CardContent className="p-0">
          {membersQuery.isError && <QueryErrorState query={membersQuery} />}
          {membersQuery.isError && membersQuery.data === undefined ? null : membersQuery.isLoading ? (
            <div className="flex items-center justify-center gap-2 py-8 text-sm text-muted-foreground">
              <Loader2 className="size-4 animate-spin" aria-hidden="true" />
              {t("opsSecurity.accessAcls.loadingMembers")}
            </div>
          ) : members.length === 0 ? (
            <EmptyState
              icon={Users}
              title={t("opsSecurity.accessAcls.noMembersTitle")}
              description={t("opsSecurity.accessAcls.noMembersDesc")}
            />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">{t("opsSecurity.accessAcls.colMember")}</TableHead>
                  <TableHead>{t("opsSecurity.accessAcls.colRole")}</TableHead>
                  <TableHead>{t("opsSecurity.accessAcls.colVisibilityScope")}</TableHead>
                  <TableHead>{t("opsSecurity.accessAcls.colPermissions")}</TableHead>
                  {isProjectAdmin ? <TableHead className="pr-6 text-right">{t("common.actions")}</TableHead> : null}
                </TableRow>
              </TableHeader>
              <TableBody>
                {members.map((member) => {
                  const isSelf = currentUserId != null && member.user_id === currentUserId;
                  const directList = member.permissions ?? [];
                  const effectiveCount = member.effective_permissions?.length ?? directList.length;
                  return (
                    <TableRow key={member.user_id}>
                      <TableCell className="pl-6">
                        <div className="flex items-center gap-2">
                          <span className="font-medium text-foreground">{member.display_name}</span>
                          {isSelf ? (
                            <Badge variant="secondary" className="text-[10px]">
                              {t("opsSecurity.accessAcls.badgeYou")}
                            </Badge>
                          ) : null}
                          {member.disabled ? (
                            <Badge variant="destructive" className="text-[10px]">
                              {t("common.disabled")}
                            </Badge>
                          ) : null}
                        </div>
                        <p className="font-mono text-[11px] text-muted-foreground">
                          {member.username ? `@${member.username}` : member.email ?? member.user_id.slice(0, 8)}
                        </p>
                      </TableCell>
                      <TableCell>
                        {isProjectAdmin ? (
                          <ResourceSelect
                            value={member.role_id ?? "direct"}
                            disabled={updateMember.isPending}
                            onValueChange={(nextRoleId) =>
                              updateMember.mutate(
                                {
                                  userId: member.user_id,
                                  body: {
                                    role_id: nextRoleId === "direct" ? null : nextRoleId,
                                    scope: member.scope,
                                    permissions: directList,
                                  },
                                },
                                {
                                  onSuccess: () => toast({ title: t("opsSecurity.accessAcls.memberRoleUpdated") }),
                                  onError: (e) =>
                                    toast({
                                      variant: "destructive",
                                      title: t("opsSecurity.accessAcls.updateFailed"),
                                      description: e.message,
                                    }),
                                }
                              )
                            }
                            className="h-8 w-44 text-xs"
                            options={[
                              directList.length > 0 || !member.role_id ? { value: "direct", label: t("opsSecurity.accessAcls.directPermissionsOnly") } : null,
                              ...roles.map((r) => ({ value: r.id, label: r.name })),
                            ]}
                          />
                        ) : (
                          <Badge variant="outline">
                            {member.role_name ?? t("opsSecurity.accessAcls.directPermissions")}
                          </Badge>
                        )}
                      </TableCell>
                      <TableCell>
                        {isProjectAdmin ? (
                          <Select
                            value={member.scope}
                            disabled={updateMember.isPending}
                            onValueChange={(nextScope) =>
                              updateMember.mutate(
                                {
                                  userId: member.user_id,
                                  body: {
                                    role_id: member.role_id,
                                    scope: nextScope === "own" ? "own" : "all",
                                    permissions: directList,
                                  },
                                },
                                { onSuccess: () => toast({ title: t("opsSecurity.accessAcls.scopeUpdated") }) }
                              )
                            }
                          >
                            <SelectTrigger className="h-8 w-44 text-xs">
                              <SelectValue />
                            </SelectTrigger>
                            <SelectContent>
                              <SelectItem value="all">{t("opsSecurity.accessAcls.scopeAll")}</SelectItem>
                              <SelectItem value="own">{t("opsSecurity.accessAcls.scopeOwnOnly")}</SelectItem>
                            </SelectContent>
                          </Select>
                        ) : (
                          <Badge variant={member.scope === "own" ? "secondary" : "outline"} className="text-xs">
                            {member.scope === "all"
                              ? t("opsSecurity.accessAcls.scopeAllShort")
                              : t("opsSecurity.accessAcls.scopeOwnOnly")}
                          </Badge>
                        )}
                      </TableCell>
                      <TableCell>
                        <div className="flex flex-wrap items-center gap-1.5">
                          <Badge variant="secondary" className="font-mono text-[11px]">
                            {t("opsSecurity.accessAcls.effectiveBadge", { count: effectiveCount })}
                          </Badge>
                          {directList.length > 0 ? (
                            <Badge variant="outline" className="font-mono text-[11px]">
                              {t("opsSecurity.accessAcls.directBadge", { count: directList.length })}
                            </Badge>
                          ) : null}
                        </div>
                      </TableCell>
                      {isProjectAdmin ? (
                        <TableCell className="pr-6 text-right">
                          <div className="inline-flex items-center gap-1">
                            <Button
                              size="sm"
                              variant="outline"
                              onClick={() => setEditingMember(member)}
                              className="gap-1.5"
                            >
                              <KeyRound className="size-3.5" aria-hidden="true" />
                              {t("opsSecurity.accessAcls.colPermissions")}
                            </Button>
                            <Button
                              variant="ghost"
                              size="icon"
                              disabled={removeMember.isPending || isSelf}
                              aria-label={t("opsSecurity.accessAcls.removeMemberAria", { name: member.display_name })}
                              onClick={() =>
                                removeMember.mutate(member.user_id, {
                                  onSuccess: () => toast({ title: t("opsSecurity.accessAcls.memberRemoved") }),
                                })
                              }
                            >
                              <Trash2 className="size-4 text-destructive" aria-hidden="true" />
                            </Button>
                          </div>
                        </TableCell>
                      ) : null}
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="flex flex-col gap-3 border-b pb-4 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <CardTitle className="flex items-center gap-2">
              <KeyRound className="size-4 text-primary" aria-hidden="true" />
              {t("opsSecurity.accessAcls.aclsTitle", { count: acls.length })}
            </CardTitle>
            <CardDescription>
              {t("opsSecurity.accessAcls.aclsDesc", {
                project: projectName || t("opsSecurity.accessAcls.thisProject"),
              })}
            </CardDescription>
          </div>
          <div className="w-full sm:w-48">
            <Select value={kindFilter} onValueChange={(v) => setKindFilter(v as "all" | ResourceKind)}>
              <SelectTrigger aria-label={t("opsSecurity.accessAcls.filterKindAria")} className="h-8 text-xs">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">{t("opsSecurity.accessAcls.allResourceKinds")}</SelectItem>
                {RESOURCE_KIND_KEYS.map((kind) => (
                  <SelectItem key={kind.value} value={kind.value}>
                    {t(kind.labelKey)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
        </CardHeader>
        <CardContent className="p-0">
          {aclsQuery.isError && <QueryErrorState query={aclsQuery} />}
          {aclsQuery.isError && aclsQuery.data === undefined ? null : aclsQuery.isLoading ? (
            <div className="flex items-center justify-center gap-2 py-10 text-sm text-muted-foreground">
              <Loader2 className="size-4 animate-spin" aria-hidden="true" />
              {t("opsSecurity.accessAcls.loadingAcls")}
            </div>
          ) : acls.length === 0 ? (
            <EmptyState
              icon={KeyRound}
              title={t("opsSecurity.accessAcls.noAclsTitle")}
              description={
                canManageAnyOwnedResource
                  ? t("opsSecurity.accessAcls.noAclsDescManager")
                  : t("opsSecurity.accessAcls.noAclsDescViewer")
              }
              action={
                canManageAnyOwnedResource ? (
                  <Button size="sm" onClick={() => setGrantOpen(true)} className="gap-1.5">
                    <Plus className="size-4" aria-hidden="true" />
                    {t("opsSecurity.accessAcls.grantObjectAcl")}
                  </Button>
                ) : null
              }
            />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">{t("opsSecurity.accessAcls.colSubject")}</TableHead>
                  <TableHead>{t("opsSecurity.accessAcls.colResource")}</TableHead>
                  <TableHead>{t("opsSecurity.accessAcls.colCustomRole")}</TableHead>
                  <TableHead>{t("opsSecurity.accessAcls.colDirectPermissions")}</TableHead>
                  <TableHead>{t("opsSecurity.accessAcls.colGranted")}</TableHead>
                  {canManageAnyOwnedResource ? (
                    <TableHead className="pr-6 text-right">{t("opsSecurity.accessAcls.colAction")}</TableHead>
                  ) : null}
                </TableRow>
              </TableHeader>
              <TableBody>
                {acls.map((acl) => {
                  const user = userById.get(acl.subject_user_id) ?? null;
                  const role = acl.role_id ? roleById.get(acl.role_id) ?? null : null;
                  const resourceName = resourceNameMap.get(`${acl.resource_kind}:${acl.resource_id}`);
                  const isSelf = currentUserId != null && acl.subject_user_id === currentUserId;

                  return (
                    <TableRow key={acl.id}>
                      <TableCell className="pl-6">
                        <div className="space-y-0.5">
                          <div className="flex items-center gap-1.5 text-sm font-medium">
                            <span>
                              {user
                                ? user.display_name
                                : isSelf
                                  ? t("opsSecurity.accessAcls.yourAccount")
                                  : t("opsSecurity.accessAcls.userFallback", { id: acl.subject_user_id.slice(0, 8) })}
                            </span>
                            {isSelf ? (
                              <Badge variant="secondary" className="text-[10px]">
                                {t("opsSecurity.accessAcls.badgeYou")}
                              </Badge>
                            ) : null}
                          </div>
                          <div className="flex items-center gap-1 font-mono text-[11px] text-muted-foreground">
                            <span>{user?.username ? `@${user.username}` : acl.subject_user_id.slice(0, 8)}</span>
                            <CopyButton value={acl.subject_user_id} label={t("opsSecurity.accessAcls.copyUserUuid")} />
                          </div>
                        </div>
                      </TableCell>
                      <TableCell>
                        <div className="space-y-0.5">
                          <div className="flex items-center gap-1.5">
                            <Badge variant="outline" className="font-mono text-[10px] uppercase">
                              {acl.resource_kind}
                            </Badge>
                            <span className="text-sm font-medium">
                              {resourceName ?? `${acl.resource_kind} ${acl.resource_id.slice(0, 8)}`}
                            </span>
                          </div>
                          <div className="flex items-center gap-1 font-mono text-[11px] text-muted-foreground">
                            <span>{acl.resource_id.slice(0, 8)}</span>
                            <CopyButton value={acl.resource_id} label={t("opsSecurity.accessAcls.copyResourceUuid")} />
                          </div>
                        </div>
                      </TableCell>
                      <TableCell>
                        {role ? (
                          <Badge variant="secondary" className="font-mono text-xs">
                            {role.name}
                          </Badge>
                        ) : (
                          <span className="text-xs text-muted-foreground">—</span>
                        )}
                      </TableCell>
                      <TableCell>
                        {acl.permissions.length > 0 ? (
                          <div className="flex flex-wrap gap-1">
                            {acl.permissions.map((perm) => (
                              <Badge key={perm} variant="outline" className="font-mono text-[10px]">
                                {perm}
                              </Badge>
                            ))}
                          </div>
                        ) : (
                          <span className="text-xs text-muted-foreground">
                            {t("opsSecurity.accessAcls.inheritedViaRole")}
                          </span>
                        )}
                      </TableCell>
                      <TableCell className="text-xs text-muted-foreground">{formatAge(acl.created_at_unix_ms)}</TableCell>
                      {canManageAnyOwnedResource ? (
                        <TableCell className="pr-6 text-right">
                          <Button
                            variant="ghost"
                            size="icon"
                            aria-label={t("opsSecurity.accessAcls.revokeAclAria", { id: acl.id })}
                            disabled={revokeAcl.isPending}
                            onClick={() =>
                              revokeAcl.mutate(acl.id, {
                                onSuccess: () => toast({ title: t("opsSecurity.accessAcls.aclRevoked") }),
                                onError: (error) =>
                                  toast({
                                    variant: "destructive",
                                    title: t("opsSecurity.accessAcls.revokeFailed"),
                                    description:
                                      error instanceof Error
                                        ? error.message
                                        : t("opsSecurity.accessAcls.revokeFailedFallback"),
                                  }),
                              })
                            }
                          >
                            <Trash2 className="size-4 text-destructive" aria-hidden="true" />
                          </Button>
                        </TableCell>
                      ) : null}
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      {canManageAnyOwnedResource ? (
        <>
          <GrantAclDialog
            projectId={projectId}
            open={grantOpen}
            onOpenChange={setGrantOpen}
            users={selectableSubjects}
            roles={roles}
            permissionCatalog={permissionCatalog}
            resourceOptionsByKind={resourceOptionsByKind}
            onGranted={(created: ObjectPermissionView) =>
              toast({
                title: t("opsSecurity.accessAcls.aclGranted"),
                description: `${created.resource_kind} ${created.resource_id.slice(0, 8)}`,
              })
            }
          />
          <TransferOwnershipDialog
            projectId={projectId}
            open={transferOpen}
            onOpenChange={setTransferOpen}
            users={selectableSubjects}
            resourceOptionsByKind={resourceOptionsByKind}
            onTransferred={(kind, id, ownerName) =>
              toast({
                title: t("opsSecurity.accessAcls.ownershipTransferred"),
                description: `${kind} ${id.slice(0, 8)} → ${ownerName ?? t("opsSecurity.accessAcls.unassigned")}`,
              })
            }
          />
        </>
      ) : null}

      <MemberPermissionsDialog
        projectId={projectId}
        member={editingMember}
        roles={roles}
        catalog={catalogQuery.data?.permissions ?? getFallbackPermissions(locale)}
        onOpenChange={(open) => !open && setEditingMember(null)}
      />
    </div>
  );
}

function MemberPermissionsDialog({
  projectId,
  member,
  roles,
  catalog,
  onOpenChange,
}: {
  projectId: string;
  member: ProjectMemberView | null;
  roles: Array<{ id: string; name: string; permissions: string[] }>;
  catalog: readonly PermissionDescriptorView[];
  onOpenChange: (open: boolean) => void;
}) {
  const { t } = useI18n();

  return (
    <Dialog open={Boolean(member)} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-3xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <KeyRound className="size-4 text-primary" aria-hidden="true" />
            {t("opsSecurity.accessAcls.memberPermsTitle", {
              name: member?.display_name ?? t("opsSecurity.accessAcls.memberFallback"),
            })}
          </DialogTitle>
          <DialogDescription>{t("opsSecurity.accessAcls.memberPermsDesc")}</DialogDescription>
        </DialogHeader>
        {member ? (
          <MemberPermissionsEditor
            key={`${member.user_id}:${member.role_id ?? "direct"}:${(member.permissions ?? []).length}`}
            projectId={projectId}
            member={member}
            roles={roles}
            catalog={catalog}
            onClose={() => onOpenChange(false)}
          />
        ) : null}
      </DialogContent>
    </Dialog>
  );
}

function MemberPermissionsEditor({
  projectId,
  member,
  roles,
  catalog,
  onClose,
}: {
  projectId: string;
  member: ProjectMemberView;
  roles: Array<{ id: string; name: string; permissions: string[] }>;
  catalog: readonly PermissionDescriptorView[];
  onClose: () => void;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const updateMember = useUpdateProjectMember(projectId);
  const [roleId, setRoleId] = React.useState<string | null>(member.role_id ?? null);
  const [scope, setScope] = React.useState<"all" | "own">(member.scope === "own" ? "own" : "all");
  const [directPerms, setDirectPerms] = React.useState<string[]>(member.permissions ?? []);

  const inherited = React.useMemo(
    () => (roleId ? roles.find((r) => r.id === roleId)?.permissions ?? [] : []),
    [roleId, roles]
  );

  const canSave = roleId !== null || directPerms.length > 0;

  return (
    <div className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label={t("opsSecurity.accessAcls.assignedRole")}>
          <ResourceSelect
            value={roleId ?? "direct"}
            onValueChange={(v) => setRoleId(v === "direct" ? null : v)}
            title={t("opsSecurity.accessAcls.assignedRole")}
            options={[
              { value: "direct", label: t("opsSecurity.accessAcls.directPermsOnlyNoRole") },
              ...roles.map((r) => ({ value: r.id, label: r.name })),
            ]}
          />
        </Field>
        <Field label={t("opsSecurity.accessAcls.colVisibilityScope")}>
          <Select value={scope} onValueChange={(v) => setScope(v === "own" ? "own" : "all")}>
            <SelectTrigger>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">{t("opsSecurity.accessAcls.scopeAll")}</SelectItem>
              <SelectItem value="own">{t("opsSecurity.accessAcls.scopeOwnOnly")}</SelectItem>
            </SelectContent>
          </Select>
        </Field>
      </div>

      <PermissionChecklist
        catalog={catalog}
        selected={directPerms}
        inherited={inherited}
        maxHeightClass="max-h-[340px]"
        onChange={setDirectPerms}
      />

      <DialogFooter className="border-t pt-4">
        <Button type="button" variant="outline" onClick={onClose}>
          {t("common.cancel")}
        </Button>
        <Button
          type="button"
          disabled={!canSave || updateMember.isPending}
          onClick={() =>
            updateMember.mutate(
              { userId: member.user_id, body: { role_id: roleId, scope, permissions: directPerms } },
              {
                onSuccess: () => {
                  toast({ title: t("opsSecurity.accessAcls.memberPermsSaved") });
                  onClose();
                },
                onError: (e) =>
                  toast({
                    variant: "destructive",
                    title: t("opsSecurity.accessAcls.saveFailed"),
                    description: e.message,
                  }),
              }
            )
          }
        >
          {updateMember.isPending ? <Loader2 className="size-4 animate-spin" aria-hidden="true" /> : null}
          {t("opsSecurity.accessAcls.savePermissions")}
        </Button>
      </DialogFooter>
    </div>
  );
}

function TransferOwnershipDialog({
  projectId,
  open,
  onOpenChange,
  users,
  resourceOptionsByKind,
  onTransferred,
}: {
  projectId: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  users: { id: string | null; display_name: string; username: string | null }[];
  resourceOptionsByKind: Record<ResourceKind, { id: string; label: string }[]>;
  onTransferred: (kind: OwnedResourceKind, id: string, ownerName: string | null) => void;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const transfer = useTransferOwnership(projectId);
  const selectableUsers = React.useMemo(
    () => users.filter((u): u is { id: string; display_name: string; username: string | null } => Boolean(u.id)),
    [users]
  );

  const [resourceKind, setResourceKind] = React.useState<OwnedResourceKind>("vm");
  const [resourceId, setResourceId] = React.useState("");
  const [ownerUserId, setOwnerUserId] = React.useState<string>("none");

  const kindOptions = resourceOptionsByKind[resourceKind];
  const effectiveResourceId = resourceId || kindOptions[0]?.id || "";
  const canSubmit = isValidUuid(effectiveResourceId) && !transfer.isPending;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>{t("opsSecurity.accessAcls.transferTitle")}</DialogTitle>
          <DialogDescription>{t("opsSecurity.accessAcls.transferDesc")}</DialogDescription>
        </DialogHeader>

        <div className="space-y-4 py-2">
          <Field label={t("opsSecurity.accessAcls.resourceKind")}>
            <Select
              value={resourceKind}
              onValueChange={(value) => {
                const nextKind = value as OwnedResourceKind;
                setResourceKind(nextKind);
                setResourceId(resourceOptionsByKind[nextKind][0]?.id ?? "");
              }}
            >
              <SelectTrigger>
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {OWNED_RESOURCE_KIND_KEYS.map((kind) => (
                  <SelectItem key={kind.value} value={kind.value}>
                    {t(kind.labelKey)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>

          <Field label={t("opsSecurity.accessAcls.targetResource")}>
            {kindOptions.length > 0 ? (
              <ResourceSelect
                value={effectiveResourceId}
                onValueChange={setResourceId}
                placeholder={t("opsSecurity.accessAcls.selectResource")}
                title={t("opsSecurity.accessAcls.targetResource")}
                options={kindOptions.map((opt) => ({ value: opt.id, label: opt.label }))}
              />
            ) : (
              <Input
                value={resourceId}
                onChange={(e) => setResourceId(e.target.value)}
                placeholder={t("opsSecurity.accessAcls.resourceUuidPlaceholder")}
              />
            )}
          </Field>

          <Field label={t("opsSecurity.accessAcls.newOwner")}>
            <ResourceSelect
              value={ownerUserId}
              onValueChange={setOwnerUserId}
              title={t("opsSecurity.accessAcls.newOwner")}
              options={[
                { value: "none", label: t("opsSecurity.accessAcls.unassignedPlatformShared") },
                ...selectableUsers.map((u) => ({ value: u.id, label: `${u.display_name} ${u.username ? `(@${u.username})` : ""}` })),
              ]}
            />
          </Field>
        </div>

        <DialogFooter className="border-t pt-4">
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            {t("common.cancel")}
          </Button>
          <Button
            disabled={!canSubmit}
            onClick={() =>
              transfer.mutate(
                {
                  resource_kind: resourceKind,
                  resource_id: effectiveResourceId,
                  owner_user_id: ownerUserId === "none" ? null : ownerUserId,
                },
                {
                  onSuccess: (updated) => {
                    onTransferred(resourceKind, effectiveResourceId, updated.owner_display_name ?? null);
                    onOpenChange(false);
                  },
                  onError: (err) =>
                    toast({
                      variant: "destructive",
                      title: t("opsSecurity.accessAcls.transferFailed"),
                      description:
                        err instanceof Error ? err.message : t("opsSecurity.accessAcls.transferFailedFallback"),
                    }),
                }
              )
            }
          >
            {transfer.isPending ? <Loader2 className="size-4 animate-spin" aria-hidden="true" /> : null}
            {t("opsSecurity.accessAcls.transferSubmit")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function GrantAclDialog({
  projectId,
  open,
  onOpenChange,
  users,
  roles,
  permissionCatalog,
  resourceOptionsByKind,
  onGranted,
}: {
  projectId: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  users: { id: string | null; display_name: string; username: string | null }[];
  roles: { id: string; name: string }[];
  permissionCatalog: readonly PermissionDescriptorView[];
  resourceOptionsByKind: Record<ResourceKind, { id: string; label: string }[]>;
  onGranted: (created: ObjectPermissionView) => void;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const grantAcl = useGrantObjectAcl(projectId);

  const selectableUsers = React.useMemo(
    () => users.filter((u): u is { id: string; display_name: string; username: string | null } => Boolean(u.id)),
    [users]
  );

  const [subjectUserId, setSubjectUserId] = React.useState("");
  const [resourceKind, setResourceKind] = React.useState<ResourceKind>("vm");
  const [resourceId, setResourceId] = React.useState("");
  const [roleId, setRoleId] = React.useState<string>("none");
  const [selectedPerms, setSelectedPerms] = React.useState<string[]>(["vm.view"]);
  const [permSearch, setPermSearch] = React.useState("");

  const kindOptions = resourceOptionsByKind[resourceKind];
  const effectiveUserId = subjectUserId || selectableUsers[0]?.id || "";
  const effectiveResourceId = resourceId || kindOptions[0]?.id || "";

  const togglePerm = (perm: string, checked: boolean) => {
    setSelectedPerms((prev) => (checked ? Array.from(new Set([...prev, perm])) : prev.filter((item) => item !== perm)));
  };

  const groupedPermissions = React.useMemo(() => {
    const needle = permSearch.trim().toLowerCase();
    const groups = new Map<string, PermissionDescriptorView[]>();
    for (const item of permissionCatalog) {
      if (
        needle &&
        !item.key.toLowerCase().includes(needle) &&
        !item.label.toLowerCase().includes(needle) &&
        !item.category.toLowerCase().includes(needle) &&
        !item.description.toLowerCase().includes(needle)
      ) {
        continue;
      }
      const list = groups.get(item.category) ?? [];
      list.push(item);
      groups.set(item.category, list);
    }
    return Array.from(groups.entries());
  }, [permSearch, permissionCatalog]);

  const canSubmit =
    isValidUuid(effectiveUserId) &&
    isValidUuid(effectiveResourceId) &&
    (roleId !== "none" || selectedPerms.length > 0) &&
    !grantAcl.isPending;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{t("opsSecurity.accessAcls.grantObjectAcl")}</DialogTitle>
          <DialogDescription>{t("opsSecurity.accessAcls.grantDesc")}</DialogDescription>
        </DialogHeader>

        <div className="space-y-4 py-2">
          <Field label={t("opsSecurity.accessAcls.targetUser")}>
            {selectableUsers.length > 0 ? (
              <ResourceSelect
                value={effectiveUserId}
                onValueChange={setSubjectUserId}
                aria-label={t("opsSecurity.accessAcls.targetUser")}
                placeholder={t("opsSecurity.accessAcls.chooseUser")}
                options={selectableUsers.map((u) => ({ value: u.id, label: `${u.display_name} ${u.username ? `(@${u.username})` : ""}` }))}
              />
            ) : (
              <Input
                id="acl-user-uuid"
                value={subjectUserId}
                onChange={(e) => setSubjectUserId(e.target.value)}
                placeholder={t("opsSecurity.accessAcls.userUuidPlaceholder")}
              />
            )}
          </Field>

          <div className="grid gap-3 sm:grid-cols-2">
            <Field label={t("opsSecurity.accessAcls.resourceKind")}>
              <Select
                value={resourceKind}
                onValueChange={(value) => {
                  const nextKind = value as ResourceKind;
                  setResourceKind(nextKind);
                  setResourceId(resourceOptionsByKind[nextKind][0]?.id ?? "");
                }}
              >
                <SelectTrigger aria-label={t("opsSecurity.accessAcls.resourceKind")}>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {RESOURCE_KIND_KEYS.map((kind) => (
                    <SelectItem key={kind.value} value={kind.value}>
                      {t(kind.labelKey)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </Field>

            <Field label={t("opsSecurity.accessAcls.customRoleOptional")}>
              <ResourceSelect
                value={roleId}
                onValueChange={setRoleId}
                aria-label={t("opsSecurity.accessAcls.colCustomRole")}
                options={[
                  { value: "none", label: t("opsSecurity.accessAcls.directPermissionsOnly") },
                  ...roles.map((r) => ({ value: r.id, label: r.name })),
                ]}
              />
            </Field>
          </div>

          <Field label={t("opsSecurity.accessAcls.targetResource")}>
            {kindOptions.length > 0 ? (
              <ResourceSelect
                value={effectiveResourceId}
                onValueChange={setResourceId}
                aria-label={t("opsSecurity.accessAcls.targetResource")}
                placeholder={t("opsSecurity.accessAcls.selectResource")}
                options={kindOptions.map((opt) => ({ value: opt.id, label: opt.label }))}
              />
            ) : (
              <Input
                id="acl-resource-uuid"
                value={resourceId}
                onChange={(e) => setResourceId(e.target.value)}
                placeholder={t("opsSecurity.accessAcls.resourceUuidBackupPlaceholder")}
              />
            )}
          </Field>

          <div className="space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-xs font-medium text-foreground">
                {t("opsSecurity.accessAcls.directPermsSelected", { count: selectedPerms.length })}
              </p>
              <div className="flex items-center gap-2">
                <Input
                  value={permSearch}
                  onChange={(e) => setPermSearch(e.target.value)}
                  placeholder={t("opsSecurity.accessAcls.filterPermsPlaceholder")}
                  className="h-7 w-44 text-xs"
                  aria-label={t("opsSecurity.accessAcls.filterPermsAria")}
                />
                {selectedPerms.length > 0 ? (
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    className="h-7 px-2 text-xs"
                    onClick={() => setSelectedPerms([])}
                  >
                    {t("opsSecurity.accessAcls.clear")}
                  </Button>
                ) : null}
              </div>
            </div>
            <div className="max-h-64 space-y-3 overflow-y-auto rounded-lg border p-3">
              {groupedPermissions.length === 0 ? (
                <p className="py-4 text-center text-xs text-muted-foreground">
                  {t("opsSecurity.accessAcls.noPermsMatch")}
                </p>
              ) : (
                groupedPermissions.map(([category, items]) => (
                  <div key={category} className="space-y-1.5">
                    <p className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
                      {category}
                    </p>
                    <div className="grid gap-1.5 sm:grid-cols-2">
                      {items.map((item) => (
                        <label
                          key={item.key}
                          title={item.description}
                          className="flex cursor-pointer items-start gap-2 rounded border border-transparent px-1.5 py-1 text-xs hover:border-border hover:bg-muted/40"
                        >
                          <Checkbox
                            className="mt-0.5"
                            checked={selectedPerms.includes(item.key)}
                            onCheckedChange={(checked) => togglePerm(item.key, Boolean(checked))}
                          />
                          <div className="min-w-0">
                            <div className="font-medium leading-tight text-foreground">{item.label}</div>
                            <div className="truncate font-mono text-[10px] text-muted-foreground">{item.key}</div>
                          </div>
                        </label>
                      ))}
                    </div>
                  </div>
                ))
              )}
            </div>
          </div>
        </div>

        <DialogFooter className="border-t pt-4">
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            {t("common.cancel")}
          </Button>
          <Button
            disabled={!canSubmit}
            onClick={() =>
              grantAcl.mutate(
                {
                  subject_user_id: effectiveUserId,
                  resource_kind: resourceKind,
                  resource_id: effectiveResourceId,
                  role_id: roleId === "none" ? null : roleId,
                  permissions: selectedPerms,
                },
                {
                  onSuccess: (created) => {
                    onGranted(created);
                    onOpenChange(false);
                  },
                  onError: (error) =>
                    toast({
                      variant: "destructive",
                      title: t("opsSecurity.accessAcls.grantFailed"),
                      description:
                        error instanceof Error ? error.message : t("opsSecurity.accessAcls.grantFailedFallback"),
                    }),
                }
              )
            }
          >
            {grantAcl.isPending ? <Loader2 className="size-4 animate-spin" aria-hidden="true" /> : null}
            {t("opsSecurity.accessAcls.grantSubmit")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
