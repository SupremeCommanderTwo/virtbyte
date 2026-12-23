"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import { ChevronDown, Loader2, Monitor, Play, Plus, Power, Search, Server, Settings2, Terminal } from "lucide-react";
import type { ManagedVm } from "@/api/types";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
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
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";

import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useToast } from "@/hooks/use-toast";
import { isValidUuid } from "@/lib/format";
import { isManageable } from "@/lib/vm";
import { useBrowserIsoSession } from "../browser-iso";
import { useAdoptVm, useInfiniteManagedVms, useVmAction } from "@/queries/compute";
import { useCustomRoles, useObjectAcls } from "@/queries/enterprise";
import { useTagAssignments, useTagCategories } from "@/queries/vsphere";
import { CopyButton } from "../copy-button";
import { CreateVmCard } from "../create-vm-card";
import { QueryErrorState } from "@/components/virtbyte/query-error-state";
import { EmptyState } from "../empty-state";
import { Field } from "../form-bits";
import { useI18n } from "../i18n-provider";
import { ResourceTagBar } from "../tag-badge";
import { SectionHeader } from "../section-header";
import { StatusBadge } from "../status-badge";
import type { SectionId } from "../types";
import { VmConsoleDialog } from "../vm-console-dialog";
import { VmPowerControls } from "../vm-power-controls";
import { VmManageSheet, type VmFeatureKind } from "../vm-manage-sheet";

export function WorkloadsSection({
  projectId,
  admin,
  canOperate = admin,
  projectRole = null,
  projectPermissions = [],
  projectScope = "all",
  currentUserId = null,
  onNavigate,
}: {
  projectId: string;
  admin: boolean;
  canOperate?: boolean;
  projectRole?: string | null;
  projectPermissions?: readonly string[];
  projectScope?: "all" | "own";
  currentUserId?: string | null;
  onNavigate: (section: SectionId) => void;
}) {
  const { t, formatBytes } = useI18n();
  const isMemberAdmin = admin || projectPermissions.includes("member.manage");
  const canProvision = admin || projectPermissions.includes("vm.provision");
  const { toast } = useToast();
  const [showCreate, setShowCreate] = React.useState(false);
  const [adoptOpen, setAdoptOpen] = React.useState(false);
  const [search, setSearch] = React.useState("");
  const [stateFilter, setStateFilter] = React.useState<"all" | "running" | "stopped" | "attention">("all");
  const [tagFilter, setTagFilter] = React.useState("all");
  const [includeDeleted, setIncludeDeleted] = React.useState(false);
  const vmsQuery = useInfiniteManagedVms(projectId, { includeDeleted });
  const tagCategoriesQuery = useTagCategories(projectId);
  const vmTagAssignmentsQuery = useTagAssignments(projectId, { resourceKind: "vm" });
  const aclsQuery = useObjectAcls(projectId, { resourceKind: "vm", enabled: !admin });
  const userAcls = (aclsQuery.data ?? []).filter((acl) => acl.subject_user_id === currentUserId);
  const rolesQuery = useCustomRoles({ enabled: !admin && userAcls.some((acl) => acl.role_id != null) });
  const vmAction = useVmAction(projectId);
  const browserIso = useBrowserIsoSession(projectId);
  const [consoleVmId, setConsoleVmId] = React.useState<string | null>(null);
  const [manageVmId, setManageVmId] = React.useState<string | null>(null);
  const [manageFeature, setManageFeature] = React.useState<VmFeatureKind>("details");
  const [shutdownVm, setShutdownVm] = React.useState<ManagedVm | null>(null);

  const openVmFeature = (vmId: string, feature: VmFeatureKind) => {
    setManageVmId(vmId);
    setManageFeature(feature);
  };

  const vms = React.useMemo(
    () => vmsQuery.data?.pages.flatMap((page) => page.items) ?? [],
    [vmsQuery.data]
  );
  const consoleVm = React.useMemo(
    () => vms.find((item) => item.id === consoleVmId) ?? null,
    [consoleVmId, vms]
  );
  const manageVm = React.useMemo(
    () => vms.find((item) => item.id === manageVmId) ?? null,
    [manageVmId, vms]
  );

  const tagCategories = React.useMemo(() => tagCategoriesQuery.data ?? [], [tagCategoriesQuery.data]);
  const filterTags = React.useMemo(() => tagCategories.flatMap((c) => c.tags ?? []), [tagCategories]);
  const vmTagsById = React.useMemo(() => {
    const map = new Map<string, typeof vmTagAssignmentsQuery.data>();
    for (const assignment of vmTagAssignmentsQuery.data ?? []) {
      const list = map.get(assignment.resource_id) ?? [];
      list.push(assignment);
      map.set(assignment.resource_id, list);
    }
    return map;
  }, [vmTagAssignmentsQuery.data]);

  function hasVmPermission(vm: ManagedVm, permission: string) {
    if (admin) return true;
    const inScope = projectScope === "all" || (currentUserId != null && vm.owner_user_id === currentUserId);
    if (inScope && projectPermissions.includes(permission)) return true;
    return userAcls.some((acl) => acl.resource_id === vm.id && (
      acl.permissions.includes(permission) ||
      rolesQuery.data?.some((role) => role.id === acl.role_id && role.permissions.includes(permission))
    ));
  }

  const filteredVms = React.useMemo(() => {
    const query = search.trim().toLowerCase();
    return vms.filter((vm) => {
      if (!includeDeleted && vm.deleted_at_unix_ms != null) return false;
      if (stateFilter === "running" && vm.observed_state !== "running") return false;
      if (stateFilter === "stopped" && vm.observed_state !== "stopped") return false;
      if (
        stateFilter === "attention" &&
        !vm.stale &&
        vm.active_task_id == null &&
        vm.drift_kind == null &&
        vm.observed_state !== "crashed"
      ) {
        return false;
      }
      if (tagFilter !== "all") {
        const vmTags = vmTagsById.get(vm.id) ?? [];
        if (!vmTags.some((a) => a.tag_id === tagFilter)) return false;
      }
      if (!query) return true;
      return (
        vm.display_name.toLowerCase().includes(query) ||
        vm.name.toLowerCase().includes(query) ||
        vm.node_name.toLowerCase().includes(query) ||
        vm.libvirt_uuid.toLowerCase().includes(query)
      );
    });
  }, [includeDeleted, search, stateFilter, tagFilter, vmTagsById, vms]);

  const handlePower = (vm: ManagedVm, operation: "start" | "shutdown") => {
    const media = browserIso(vm.id);
    vmAction.mutate(
      { vm, operation, browserMediaSessionId: operation === "start" && media?.phase === "staged" ? media.sessionId : undefined },
      {
        onSuccess: () => {
          toast({
            title:
              operation === "start"
                ? t("computeCatalog.workloads.startRequested")
                : t("computeCatalog.workloads.shutdownRequested"),
            description: t("computeCatalog.workloads.powerTransitionQueued", { name: vm.display_name }),
          });
        },
        onError: (error) => {
          toast({
            variant: "destructive",
            title: t("computeCatalog.workloads.powerRefusedTitle"),
            description: error instanceof Error ? error.message : t("computeCatalog.workloads.powerRefusedFallback"),
          });
        },
      }
    );
  };

  return (
    <div className="space-y-5">
      <SectionHeader
        eyebrow={t("workloads.eyebrow")}
        title={t("workloads.title")}
        description={t("workloads.description")}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            {admin ? (
              <Button variant="outline" onClick={() => setAdoptOpen(true)} className="gap-1.5">
                <Terminal className="size-4" aria-hidden="true" />
                {t("workloads.adoptVm")}
              </Button>
            ) : (
              <Badge variant={canOperate ? "secondary" : "outline"} className="text-xs">
                {`${projectRole ?? t("header.projectMember")} · ${projectScope === "own" ? t("computeCatalog.workloads.scopeOwn") : t("common.all")}`}
              </Badge>
            )}
            {canProvision ? (
              <Button onClick={() => setShowCreate((prev) => !prev)} className="gap-1.5">
                <Plus className="size-4" aria-hidden="true" />
                {showCreate ? t("common.close") : t("workloads.newVm")}
              </Button>
            ) : null}
          </div>
        }
      />

      {canProvision && showCreate ? (
        <CreateVmCard projectId={projectId} onNavigate={onNavigate} onCancel={() => setShowCreate(false)} />
      ) : null}

      <Card>
        <CardHeader className="flex flex-col gap-4 border-b pb-4 lg:flex-row lg:items-center lg:justify-between">
          <div>
            <CardTitle>{t("workloads.title")}</CardTitle>
            <CardDescription>{filteredVms.length}</CardDescription>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            <div className="inline-flex rounded-lg border bg-muted/40 p-0.5">
              {(
                [
                  { id: "all", label: t("workloads.allStates") },
                  { id: "running", label: t("workloads.runningOnly") },
                  { id: "stopped", label: t("workloads.stoppedOnly") },
                  { id: "attention", label: t("workloads.attentionOnly") },
                ] as const
              ).map((tab) => (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => setStateFilter(tab.id)}
                  aria-pressed={stateFilter === tab.id}
                  className={
                    stateFilter === tab.id
                      ? "cursor-pointer rounded-sm border border-primary/30 bg-accent px-2.5 py-1 text-xs font-semibold text-primary"
                      : "cursor-pointer rounded-sm border border-transparent px-2.5 py-1 text-xs font-medium text-muted-foreground hover:text-foreground"
                  }
                >
                  {tab.label}
                </button>
              ))}
            </div>

            <div className="relative w-full sm:w-56">
              <Search
                className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground"
                aria-hidden="true"
              />
              <Input
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder={t("workloads.searchPlaceholder")}
                className="pl-8"
              />
            </div>

            {filterTags.length > 0 ? (
              <ResourceSelect
                value={tagFilter}
                onValueChange={setTagFilter}
                className="w-44"
                placeholder={t("workloads.allTags")}
                options={[
                  { value: "all", label: t("workloads.allTags") },
                  ...filterTags.map((tag) => ({ value: tag.id, label: `${tag.category_name ? `${tag.category_name}: ` : ""}${tag.name}` })),
                ]}
              />
            ) : null}

            <label className="flex cursor-pointer items-center gap-2 rounded-md border bg-background px-2.5 py-1.5 text-xs text-muted-foreground hover:text-foreground">
              <Checkbox
                checked={includeDeleted}
                onCheckedChange={(checked) => setIncludeDeleted(Boolean(checked))}
              />
              {t("workloads.showDeleted")}
            </label>
          </div>
        </CardHeader>

        <CardContent className="p-0">
          {aclsQuery.isError && <QueryErrorState query={aclsQuery} />}
          {rolesQuery.isError && <QueryErrorState query={rolesQuery} />}
          {vmsQuery.isError && <QueryErrorState query={vmsQuery} />}
          {vmsQuery.isError && vmsQuery.data === undefined ? null : vmsQuery.isLoading ? (
            <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground">
              <Loader2 className="size-4 animate-spin" aria-hidden="true" />
              {t("common.loading")}
            </div>
          ) : filteredVms.length === 0 ? (
            <EmptyState
              icon={Server}
              title={t("workloads.emptyTitle")}
              description={t("workloads.emptyDesc")}
              action={
                canProvision && !showCreate ? (
                  <Button size="sm" onClick={() => setShowCreate(true)} className="gap-1.5">
                    <Plus className="size-4" aria-hidden="true" />
                    {t("workloads.newVm")}
                  </Button>
                ) : null
              }
            />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">{t("workloads.colName")}</TableHead>
                  <TableHead>{t("workloads.colNode")}</TableHead>
                  <TableHead className="text-right">{t("workloads.colCompute")}</TableHead>
                  <TableHead>{t("workloads.colState")}</TableHead>
                  <TableHead>{t("computeCatalog.workloads.colOwner")}</TableHead>
                  <TableHead>{t("computeCatalog.workloads.colOrigin")}</TableHead>
                  <TableHead className="pr-6 text-right">{t("workloads.colActions")}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {filteredVms.map((vm) => {
                  const deleted = vm.deleted_at_unix_ms != null;
                  const busy = vm.active_task_id != null;
                  const isRunning = vm.observed_state === "running";
                  const valid = vm.adopted && !deleted && !vm.stale;
                  const powerBusy = busy || vmAction.isPending;
                  const mediaPhase = browserIso(vm.id)?.phase;
                  const consoleAvailable = !deleted && vm.adopted;
                  const canPower = hasVmPermission(vm, "vm.operate");
                  const canConsole = hasVmPermission(vm, "vm.console");
                  const isOwner = Boolean(currentUserId && vm.owner_user_id === currentUserId);
                  const canManageVm = isMemberAdmin || isOwner;

                  return (
                    <TableRow key={vm.id} data-state={vm.id === manageVmId || vm.id === consoleVmId ? "selected" : undefined} className={deleted ? "opacity-60" : undefined}>
                      <TableCell className="pl-6">
                        <div className="space-y-0.5">
                          <div className="flex items-center gap-2">
                            <Monitor className="size-4 shrink-0 text-primary" aria-hidden="true" />
                            <button
                              type="button"
                              onClick={() => openVmFeature(vm.id, "details")}
                              className="cursor-pointer text-left font-medium text-foreground hover:text-primary hover:underline underline-offset-4"
                            >
                              {vm.display_name}
                            </button>
                            {deleted ? <Badge variant="outline">{t("computeCatalog.workloads.deletedBadge")}</Badge> : null}
                          </div>
                          <div className="flex items-center gap-1 font-mono text-[11px] text-muted-foreground">
                            <span>{vm.name}</span>
                            <span>·</span>
                            <span>{vm.libvirt_uuid.slice(0, 8)}</span>
                            <CopyButton
                              value={vm.libvirt_uuid}
                              label={t("computeCatalog.workloads.copyUuid", { uuid: vm.libvirt_uuid })}
                            />
                          </div>
                          {!deleted ? (
                            <div className="pt-1">
                              <ResourceTagBar
                                projectId={projectId}
                                resourceKind="vm"
                                resourceId={vm.id}
                                assignments={vmTagsById.get(vm.id) ?? []}
                                categories={tagCategories}
                                canEdit={canOperate}
                              />
                            </div>
                          ) : null}
                        </div>
                      </TableCell>
                      <TableCell className="text-muted-foreground">{vm.node_name}</TableCell>
                      <TableCell className="text-right font-mono text-xs tabular-nums text-muted-foreground">
                        {vm.vcpus} {t("units.vcpu")} · {formatBytes(vm.memory_bytes)}
                      </TableCell>
                      <TableCell>
                        <div className="flex flex-wrap items-center gap-1.5">
                          <StatusBadge status={vm.observed_state ?? "unknown"} />
                          {vm.drift_kind ? <StatusBadge status={vm.drift_kind} /> : null}
                          {vm.stale ? <StatusBadge status="stale" /> : null}
                          {busy ? (
                            <StatusBadge status="pending" labelOverride={t("computeCatalog.workloads.taskActive")} />
                          ) : null}
                        </div>
                      </TableCell>
                      <TableCell>
                        <div className="flex items-center gap-1.5 text-xs">
                          <span className="text-foreground">
                            {vm.owner_display_name ??
                              (vm.owner_user_id
                                ? vm.owner_user_id.slice(0, 8)
                                : t("computeCatalog.workloads.ownerPlatform"))}
                          </span>
                          {isOwner ? (
                            <Badge variant="secondary" className="text-[10px]">
                              {t("computeCatalog.workloads.ownerYou")}
                            </Badge>
                          ) : null}
                        </div>
                      </TableCell>
                      <TableCell>
                        <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
                          <span className="capitalize">
                            {vm.origin === "managed"
                              ? t("computeCatalog.workloads.originManaged")
                              : vm.origin === "adopted"
                                ? t("computeCatalog.workloads.originAdopted")
                                : vm.origin === "discovered"
                                  ? t("computeCatalog.workloads.originDiscovered")
                                  : vm.origin}
                          </span>
                          {vm.adopted ? <StatusBadge status="adopted" /> : null}
                          <span className="font-mono text-[11px]">g{vm.generation}</span>
                        </div>
                      </TableCell>
                      <TableCell className="pr-6 text-right">
                        <div className="inline-flex items-center justify-end gap-1.5">
                          <Button
                            variant="outline"
                            size="sm"
                            disabled={!canConsole || !consoleAvailable}
                            onClick={() => setConsoleVmId(vm.id)}
                            title={
                              !canConsole
                                ? t("common.permissionRequired")
                                : t("workloads.openConsole")
                            }
                            className="gap-1.5"
                          >
                            <Monitor className="size-3.5" aria-hidden="true" />
                            {t("workloads.openConsole")}
                          </Button>
                          {isRunning ? (
                            <Button
                              variant="outline"
                              size="sm"
                              disabled={!canPower || !valid || powerBusy}
                              onClick={() => setShutdownVm(vm)}
                              title={!canPower ? t("common.permissionRequired") : undefined}
                              className="gap-1.5"
                            >
                              <Power className="size-3.5" aria-hidden="true" />
                              {t("workloads.stop")}
                            </Button>
                          ) : (
                            <Button
                              variant="outline"
                              size="sm"
                              disabled={
                                !canPower || !valid || powerBusy || vm.observed_state !== "stopped" ||
                                mediaPhase === "connecting" || mediaPhase === "ejecting"
                              }
                              onClick={() => handlePower(vm, "start")}
                              title={!canPower ? t("common.permissionRequired") : undefined}
                              className="gap-1.5"
                            >
                              <Play className="size-3.5" aria-hidden="true" />
                              {t("workloads.startVm")}
                            </Button>
                          )}
                          {(isRunning || vm.observed_state === "paused") && <VmPowerControls projectId={projectId} vm={vm} canOperate={canPower} canForce={hasVmPermission(vm, "vm.force_stop")} />}
                          {canManageVm && isManageable(vm) ? (
                            <DropdownMenu>
                              <DropdownMenuTrigger asChild>
                                <Button variant="ghost" size="sm" className="gap-1.5">
                                  <Settings2 className="size-3.5" aria-hidden="true" />
                                  {t("workloads.manage")}
                                  <ChevronDown className="size-3 opacity-60" aria-hidden="true" />
                                </Button>
                              </DropdownMenuTrigger>
                              <DropdownMenuContent align="end">
                                <DropdownMenuItem onSelect={() => openVmFeature(vm.id, "details")}>
                                  {t("vmFeatures.detailsTitle")}
                                </DropdownMenuItem>
                                <DropdownMenuItem onSelect={() => openVmFeature(vm.id, "configure")}>
                                  {t("vmFeatures.configureTitle")}
                                </DropdownMenuItem>
                                <DropdownMenuItem onSelect={() => openVmFeature(vm.id, "snapshots")}>
                                  {t("vmFeatures.snapshotsTitle")}
                                </DropdownMenuItem>
                                <DropdownMenuItem onSelect={() => openVmFeature(vm.id, "backups")}>
                                  {t("vmFeatures.backupsTitle")}
                                </DropdownMenuItem>
                                <DropdownMenuItem onSelect={() => openVmFeature(vm.id, "storage")}>
                                  {t("vmFeatures.storageTitle")}
                                </DropdownMenuItem>
                                <DropdownMenuSeparator />
                                <DropdownMenuItem onSelect={() => openVmFeature(vm.id, "online")}>
                                  {t("vmFeatures.onlineTitle")}
                                </DropdownMenuItem>
                                <DropdownMenuItem onSelect={() => openVmFeature(vm.id, "resilience")}>
                                  {t("vmFeatures.resilienceTitle")}
                                </DropdownMenuItem>
                                <DropdownMenuItem onSelect={() => openVmFeature(vm.id, "extensions")}>
                                  {t("vmFeatures.extensionsTitle")}
                                </DropdownMenuItem>
                                <DropdownMenuSeparator />
                                <DropdownMenuItem
                                  variant="destructive"
                                  onSelect={() => openVmFeature(vm.id, "power")}
                                >
                                  {t("vmFeatures.powerTitle")}
                                </DropdownMenuItem>
                              </DropdownMenuContent>
                            </DropdownMenu>
                          ) : (
                            <Button
                              variant="ghost"
                              size="sm"
                              onClick={() => openVmFeature(vm.id, "details")}
                              className="gap-1.5"
                            >
                              <Settings2 className="size-3.5" aria-hidden="true" />
                              {t("workloads.details")}
                            </Button>
                          )}
                        </div>
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          )}
          {vmsQuery.hasNextPage ? (
            <div className="flex justify-center border-t py-4">
              <Button
                variant="outline"
                size="sm"
                onClick={() => vmsQuery.fetchNextPage()}
                disabled={vmsQuery.isFetchingNextPage}
              >
                {vmsQuery.isFetchingNextPage ? t("common.loading") : t("common.loadMore")}
              </Button>
            </div>
          ) : null}
        </CardContent>
      </Card>

      <VmConsoleDialog
        admin={admin}
        canOperate={Boolean(consoleVm && hasVmPermission(consoleVm, "vm.operate"))}
        canForce={Boolean(consoleVm && hasVmPermission(consoleVm, "vm.force_stop"))}
        projectId={projectId}
        vm={consoleVm}
        open={Boolean(consoleVm)}
        onOpenChange={(open) => {
          if (!open) setConsoleVmId(null);
        }}
      />

      <VmManageSheet
        projectId={projectId}
        vm={manageVm}
        feature={manageFeature}
        admin={admin}
        canManage={Boolean(
          manageVm && (isMemberAdmin || (currentUserId && manageVm.owner_user_id === currentUserId))
        )}
        currentUserId={currentUserId}
        open={Boolean(manageVm)}
        onOpenChange={(open) => {
          if (!open) setManageVmId(null);
        }}
      />

      <AlertDialog open={Boolean(shutdownVm)} onOpenChange={(open) => !open && setShutdownVm(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("workloads.shutdownConfirmTitle", { name: shutdownVm?.display_name ?? "" })}</AlertDialogTitle>
            <AlertDialogDescription>{t("workloads.shutdownConfirmDesc")}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t("common.cancel")}</AlertDialogCancel>
            <AlertDialogAction
              onClick={() => {
                if (shutdownVm) handlePower(shutdownVm, "shutdown");
                setShutdownVm(null);
              }}
            >
              {t("workloads.gracefulShutdown")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      {admin ? (
        <AdoptByUuidDialog
          projectId={projectId}
          open={adoptOpen}
          onOpenChange={setAdoptOpen}
        />
      ) : null}
    </div>
  );
}

function AdoptByUuidDialog({
  projectId,
  open,
  onOpenChange,
}: {
  projectId: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const adopt = useAdoptVm();
  const [nodeId, setNodeId] = React.useState("");
  const [libvirtUuid, setLibvirtUuid] = React.useState("");

  const valid = isValidUuid(nodeId) && isValidUuid(libvirtUuid);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!valid || adopt.isPending) return;
    adopt.mutate(
      { nodeId: nodeId.trim(), libvirtUuid: libvirtUuid.trim(), projectId },
      {
        onSuccess: () => {
          toast({
            title: t("computeCatalog.workloads.adoptQueuedTitle"),
            description: t("computeCatalog.workloads.adoptQueuedDesc", { uuid: libvirtUuid.trim().slice(0, 8) }),
          });
          setNodeId("");
          setLibvirtUuid("");
          onOpenChange(false);
        },
        onError: (error) => {
          toast({
            variant: "destructive",
            title: t("computeCatalog.workloads.adoptRefusedTitle"),
            description: error instanceof Error ? error.message : t("computeCatalog.workloads.adoptRefusedFallback"),
          });
        },
      }
    );
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t("workloads.adoptTitle")}</DialogTitle>
          <DialogDescription>{t("workloads.adoptDesc")}</DialogDescription>
        </DialogHeader>
        <form onSubmit={handleSubmit} className="space-y-4">
          <Field
            label={t("workloads.nodeUuid")}
            htmlFor="adopt-node-id"
            required
            error={nodeId.trim() && !isValidUuid(nodeId) ? t("workloads.nodeUuid") : undefined}
          >
            <Input
              id="adopt-node-id"
              value={nodeId}
              aria-invalid={nodeId.trim() && !isValidUuid(nodeId) ? true : undefined}
              onChange={(e) => setNodeId(e.target.value)}
              placeholder="00000000-0000-0000-0000-000000000000"
              className="font-mono text-xs"
            />
          </Field>
          <Field
            label={t("workloads.domainUuid")}
            htmlFor="adopt-domain-uuid"
            required
            error={libvirtUuid.trim() && !isValidUuid(libvirtUuid) ? t("workloads.domainUuid") : undefined}
          >
            <Input
              id="adopt-domain-uuid"
              value={libvirtUuid}
              aria-invalid={libvirtUuid.trim() && !isValidUuid(libvirtUuid) ? true : undefined}
              onChange={(e) => setLibvirtUuid(e.target.value)}
              placeholder="00000000-0000-0000-0000-000000000000"
              className="font-mono text-xs"
            />
          </Field>
          {adopt.error ? (
            <p className="text-xs text-destructive" role="alert">
              {adopt.error instanceof Error ? adopt.error.message : t("workloads.actionFailed")}
            </p>
          ) : null}
          <DialogFooter className="pt-2">
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              {t("common.cancel")}
            </Button>
            <Button type="submit" disabled={!valid || adopt.isPending}>
              {adopt.isPending ? t("common.loading") : t("workloads.adoptSubmit")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
