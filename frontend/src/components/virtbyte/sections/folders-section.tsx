"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import {
  Camera,
  ChevronDown,
  ChevronRight,
  Folder,
  FolderOpen,
  FolderPlus,
  FolderTree,
  Pencil,
  Play,
  PowerOff,
  Plus,
  Square,
  Trash2,
  X,
} from "lucide-react";
import type {
  FolderBulkActionResult,
  FolderItemView,
  FolderKind,
  FolderResourceKind,
  FolderView,
} from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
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
import { useToast } from "@/hooks/use-toast";
import { useManagedVms } from "@/queries/compute";
import {
  useAssignFolderItem,
  useCreateFolder,
  useDeleteFolder,
  useFolderBulkVmAction,
  useInventoryTree,
  useUnassignFolderItem,
  useUpdateFolder,
} from "@/queries/folders";
import { useTemplates } from "@/queries/templates";
import { useVapps } from "@/queries/vsphere";
import { QueryErrorState } from "@/components/virtbyte/query-error-state";
import { EmptyState } from "../empty-state";
import { Field } from "../form-bits";
import { useI18n } from "../i18n-provider";
import { SectionHeader } from "../section-header";
import { StatusBadge } from "../status-badge";

const FOLDER_KINDS: FolderKind[] = ["mixed", "vm", "template"];

export function FoldersSection({ projectId, canOperate }: { projectId: string; canOperate: boolean }) {
  const { t } = useI18n();
  const { toast } = useToast();
  const treeQuery = useInventoryTree(projectId);
  const vmsQuery = useManagedVms(projectId);
  const templatesQuery = useTemplates(projectId);
  const vappsQuery = useVapps(projectId);

  const createFolder = useCreateFolder(projectId);
  const updateFolder = useUpdateFolder(projectId);
  const deleteFolder = useDeleteFolder(projectId);
  const assignItem = useAssignFolderItem(projectId);
  const unassignItem = useUnassignFolderItem(projectId);
  const bulkAction = useFolderBulkVmAction(projectId);

  const folders = React.useMemo(() => treeQuery.data?.folders ?? [], [treeQuery.data]);
  const items = React.useMemo(() => treeQuery.data?.items ?? [], [treeQuery.data]);
  const vms = React.useMemo(() => (vmsQuery.data ?? []).filter((vm) => vm.deleted_at_unix_ms == null), [vmsQuery.data]);
  const templates = React.useMemo(() => templatesQuery.data ?? [], [templatesQuery.data]);
  const vapps = React.useMemo(() => vappsQuery.data ?? [], [vappsQuery.data]);

  const [selectedFolderId, setSelectedFolderId] = React.useState("");
  const [collapsed, setCollapsed] = React.useState<Record<string, boolean>>({});

  const [editorOpen, setEditorOpen] = React.useState(false);
  const [editingFolder, setEditingFolder] = React.useState<FolderView | null>(null);
  const [folderName, setFolderName] = React.useState("");
  const [folderKind, setFolderKind] = React.useState<FolderKind>("mixed");
  const [folderParentId, setFolderParentId] = React.useState<string>("__root__");

  const [assignKind, setAssignKind] = React.useState<FolderResourceKind>("vm");
  const [assignResourceId, setAssignResourceId] = React.useState("");
  const [bulkReason, setBulkReason] = React.useState(() => t("computeCatalog.folders.defaultBulkReason"));
  const [snapPrefix, setSnapPrefix] = React.useState("folder-snap");
  const [lastBulkResult, setLastBulkResult] = React.useState<FolderBulkActionResult | null>(null);

  const folderKindLabel = (kind: FolderKind) => {
    if (kind === "mixed") return t("computeCatalog.folders.kindMixed");
    if (kind === "vm") return t("computeCatalog.folders.kindVm");
    return t("computeCatalog.folders.kindTemplate");
  };

  const resourceKindBadgeLabel = (kind: FolderResourceKind) => {
    if (kind === "vm") return t("computeCatalog.folders.kindVm");
    if (kind === "template") return t("computeCatalog.folders.kindTemplate");
    return t("computeCatalog.folders.kindVapp");
  };

  const bulkOpLabel = (op: string) => {
    if (op === "start") return t("computeCatalog.folders.opStart");
    if (op === "shutdown") return t("computeCatalog.folders.opShutdown");
    if (op === "force_stop") return t("computeCatalog.folders.opForceStop");
    if (op === "snapshot") return t("computeCatalog.folders.opSnapshot");
    return op;
  };

  const activeFolder = React.useMemo(
    () => (selectedFolderId ? folders.find((f) => f.id === selectedFolderId) : folders[0]) ?? folders[0] ?? null,
    [folders, selectedFolderId]
  );

  const resourceLookup = React.useMemo(() => {
    const map = new Map<string, { label: string; state?: string }>();
    for (const vm of vms) {
      map.set(`vm:${vm.id}`, { label: vm.display_name, state: vm.observed_state ?? vm.desired_power });
    }
    for (const tpl of templates) {
      map.set(`template:${tpl.id}`, { label: tpl.name, state: "READY" });
    }
    for (const vapp of vapps) {
      map.set(`vapp:${vapp.id}`, {
        label: vapp.name,
        state: t("computeCatalog.folders.tierMembers", { count: vapp.members?.length ?? 0 }),
      });
    }
    return map;
  }, [vms, templates, vapps, t]);

  const placedKeys = React.useMemo(() => new Set(items.map((item) => `${item.resource_kind}:${item.resource_id}`)), [items]);

  const childrenByParent = React.useMemo(() => {
    const map = new Map<string | null, FolderView[]>();
    const folderIds = new Set(folders.map((f) => f.id));
    for (const folder of folders) {
      const parentKey = folder.parent_id && folderIds.has(folder.parent_id) ? folder.parent_id : null;
      const list = map.get(parentKey) ?? [];
      list.push(folder);
      map.set(parentKey, list);
    }
    return map;
  }, [folders]);

  const itemsByFolder = React.useMemo(() => {
    const map = new Map<string, FolderItemView[]>();
    for (const item of items) {
      const list = map.get(item.folder_id) ?? [];
      list.push(item);
      map.set(item.folder_id, list);
    }
    return map;
  }, [items]);

  const candidateResources = React.useMemo(() => {
    if (assignKind === "vm") {
      return vms.map((vm) => ({ id: vm.id, label: vm.display_name }));
    }
    if (assignKind === "template") {
      return templates.map((tpl) => ({ id: tpl.id, label: tpl.name }));
    }
    return vapps.map((vapp) => ({ id: vapp.id, label: vapp.name }));
  }, [assignKind, vms, templates, vapps]);

  const openCreateModal = (parentId: string | null) => {
    setEditingFolder(null);
    setFolderName("");
    setFolderKind("mixed");
    setFolderParentId(parentId ?? "__root__");
    setEditorOpen(true);
  };

  const openEditModal = (folder: FolderView) => {
    setEditingFolder(folder);
    setFolderName(folder.name);
    setFolderKind(folder.kind);
    setFolderParentId(folder.parent_id ?? "__root__");
    setEditorOpen(true);
  };

  const handleSaveFolder = (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = folderName.trim();
    if (!trimmed) return;
    const parentId = folderParentId === "__root__" ? null : folderParentId;

    if (editingFolder) {
      updateFolder.mutate(
        {
          folderId: editingFolder.id,
          body: {
            name: trimmed,
            parent_id: parentId,
            move_to_root: parentId === null,
          },
        },
        {
          onSuccess: () => {
            setEditorOpen(false);
            toast({ title: t("computeCatalog.folders.updatedTitle"), description: trimmed });
          },
          onError: (err) =>
            toast({
              variant: "destructive",
              title: t("computeCatalog.folders.updateFailedTitle"),
              description: err instanceof Error ? err.message : t("computeCatalog.folders.updateFailedFallback"),
            }),
        }
      );
      return;
    }

    createFolder.mutate(
      { name: trimmed, kind: folderKind, parent_id: parentId },
      {
        onSuccess: (created) => {
          setEditorOpen(false);
          setSelectedFolderId(created.id);
          toast({ title: t("computeCatalog.folders.createdTitle"), description: created.path });
        },
        onError: (err) =>
          toast({
            variant: "destructive",
            title: t("computeCatalog.folders.createFailedTitle"),
            description: err instanceof Error ? err.message : t("computeCatalog.folders.createFailedFallback"),
          }),
      }
    );
  };

  const runBulk = (operation: "start" | "force_stop" | "shutdown" | "snapshot") => {
    if (!activeFolder) return;
    bulkAction.mutate(
      {
        folderId: activeFolder.id,
        body: {
          operation,
          reason: bulkReason.trim() || t("computeCatalog.folders.defaultBulkReason"),
          snapshot_name_prefix: snapPrefix.trim() || "folder-snap",
        },
      },
      {
        onSuccess: (result) => {
          setLastBulkResult(result);
          toast({
            title: t("computeCatalog.folders.subtreeQueuedTitle", { operation: bulkOpLabel(operation) }),
            description: t("computeCatalog.folders.subtreeResultSummary", {
              queued: result.queued.length,
              skipped: result.skipped.length,
              total: result.requested_count,
            }),
          });
        },
        onError: (err) =>
          toast({
            variant: "destructive",
            title: t("computeCatalog.folders.bulkFailedTitle"),
            description: err instanceof Error ? err.message : t("computeCatalog.folders.bulkFailedFallback"),
          }),
      }
    );
  };

  function renderTreeBranch(folder: FolderView, depth: number): React.ReactNode {
    const childFolders = childrenByParent.get(folder.id) ?? [];
    const childItems = itemsByFolder.get(folder.id) ?? [];
    const isCollapsed = Boolean(collapsed[folder.id]);
    const isSelected = activeFolder?.id === folder.id;

    return (
      <div key={folder.id} className="space-y-1">
        <div
          className={`flex items-center justify-between gap-2 rounded-md px-2 py-1.5 text-sm transition-colors ${
            isSelected ? "bg-primary/10 text-foreground" : "hover:bg-muted/50"
          }`}
          style={{ paddingLeft: `${depth * 18 + 8}px` }}
        >
          <div className="flex min-w-0 flex-1 items-center gap-1.5">
            <button
              type="button"
              aria-label={
                isCollapsed
                  ? t("computeCatalog.folders.expandFolder", { name: folder.name })
                  : t("computeCatalog.folders.collapseFolder", { name: folder.name })
              }
              className="rounded p-0.5 text-muted-foreground hover:bg-muted"
              onClick={() => setCollapsed((prev) => ({ ...prev, [folder.id]: !prev[folder.id] }))}
            >
              {childFolders.length > 0 || childItems.length > 0 ? (
                isCollapsed ? <ChevronRight className="size-3.5" /> : <ChevronDown className="size-3.5" />
              ) : (
                <span className="inline-block size-3.5" />
              )}
            </button>
            <button
              type="button"
              className="flex min-w-0 flex-1 items-center gap-2 text-left"
              onClick={() => setSelectedFolderId(folder.id)}
            >
              {isSelected ? (
                <FolderOpen className="size-4 shrink-0 text-primary" aria-hidden="true" />
              ) : (
                <Folder className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
              )}
              <span className="truncate font-medium">{folder.name}</span>
              <Badge variant="outline" className="text-[10px]">
                {folderKindLabel(folder.kind)}
              </Badge>
              {childItems.length > 0 ? (
                <span className="text-xs text-muted-foreground">({childItems.length})</span>
              ) : null}
            </button>
          </div>
          {canOperate ? (
            <div className="flex shrink-0 items-center gap-0.5">
              <Button
                type="button"
                size="icon"
                className="size-7"
                variant="ghost"
                title={t("computeCatalog.folders.addSubfolder")}
                onClick={() => openCreateModal(folder.id)}
              >
                <FolderPlus className="size-3.5" aria-hidden="true" />
              </Button>
              <Button
                type="button"
                size="icon"
                className="size-7"
                variant="ghost"
                title={t("computeCatalog.folders.renameOrMove")}
                onClick={() => openEditModal(folder)}
              >
                <Pencil className="size-3.5" aria-hidden="true" />
              </Button>
              <Button
                type="button"
                size="icon"
                className="size-7"
                variant="ghost"
                title={t("computeCatalog.folders.deleteFolder")}
                disabled={deleteFolder.isPending}
                onClick={() =>
                  deleteFolder.mutate(folder.id, {
                    onSuccess: () => toast({ title: t("computeCatalog.folders.deletedTitle"), description: folder.name }),
                  })
                }
              >
                <Trash2 className="size-3.5" aria-hidden="true" />
              </Button>
            </div>
          ) : null}
        </div>

        {!isCollapsed ? (
          <div className="space-y-1">
            {childItems.map((item) => {
              const info = resourceLookup.get(`${item.resource_kind}:${item.resource_id}`);
              return (
                <div
                  key={item.id}
                  className="flex items-center justify-between gap-2 rounded-md py-1 pr-2 text-xs text-muted-foreground hover:bg-muted/30"
                  style={{ paddingLeft: `${(depth + 1) * 18 + 24}px` }}
                >
                  <div className="flex min-w-0 items-center gap-2">
                    <Badge variant="secondary" className="text-[10px] uppercase">
                      {resourceKindBadgeLabel(item.resource_kind)}
                    </Badge>
                    <span className="truncate font-medium text-foreground">
                      {info?.label ?? item.resource_id.slice(0, 8)}
                    </span>
                    {info?.state ? <StatusBadge status={info.state} /> : null}
                  </div>
                  {canOperate ? (
                    <Button
                      type="button"
                      size="icon"
                      className="size-6"
                      variant="ghost"
                      title={t("computeCatalog.folders.removeFromFolder")}
                      onClick={() =>
                        unassignItem.mutate({
                          resourceKind: item.resource_kind,
                          resourceId: item.resource_id,
                        })
                      }
                    >
                      <X className="size-3" aria-hidden="true" />
                    </Button>
                  ) : null}
                </div>
              );
            })}
            {childFolders.map((sub) => renderTreeBranch(sub, depth + 1))}
          </div>
        ) : null}
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.compute")}
        title={t("nav.sections.folders")}
        description={t("sections.descriptions.folders")}
        actions={
          canOperate ? (
            <Button type="button" size="sm" onClick={() => openCreateModal(null)}>
              <Plus className="size-3.5" aria-hidden="true" />
              {t("computeCatalog.folders.newRootFolder")}
            </Button>
          ) : null
        }
      />

      {treeQuery.isError && <QueryErrorState query={treeQuery} />}
      {treeQuery.isError && treeQuery.data === undefined ? null : folders.length === 0 && !treeQuery.isPending ? (
        <EmptyState
          icon={FolderTree}
          title={t("computeCatalog.folders.emptyTitle")}
          description={t("computeCatalog.folders.emptyDesc")}
          action={
            canOperate ? (
              <Button type="button" size="sm" onClick={() => openCreateModal(null)}>
                <Plus className="size-3.5" aria-hidden="true" />
                {t("computeCatalog.folders.createFirst")}
              </Button>
            ) : undefined
          }
        />
      ) : (
        <div className="grid gap-6 lg:grid-cols-12">
          <Card className="lg:col-span-6">
            <CardHeader>
              <CardTitle className="text-base">{t("computeCatalog.folders.explorerTitle")}</CardTitle>
              <CardDescription>
                {t("computeCatalog.folders.explorerSummary", {
                  folders:
                    folders.length === 1
                      ? t("computeCatalog.folders.folderCountOne", { count: folders.length })
                      : t("computeCatalog.folders.folderCountMany", { count: folders.length }),
                  items:
                    items.length === 1
                      ? t("computeCatalog.folders.itemCountOne", { count: items.length })
                      : t("computeCatalog.folders.itemCountMany", { count: items.length }),
                })}
              </CardDescription>
            </CardHeader>
            <CardContent className="space-y-1">
              {(childrenByParent.get(null) ?? []).map((root) => renderTreeBranch(root, 0))}
            </CardContent>
          </Card>

          <div className="space-y-6 lg:col-span-6">
            {activeFolder ? (
              <>
                <Card>
                  <CardHeader>
                    <CardTitle className="flex flex-wrap items-center gap-2 text-base">
                      <span>{activeFolder.name}</span>
                      <Badge variant="outline">{folderKindLabel(activeFolder.kind)}</Badge>
                    </CardTitle>
                    <CardDescription className="font-mono text-xs">{activeFolder.path}</CardDescription>
                  </CardHeader>
                  <CardContent className="space-y-4">
                    <div className="space-y-3 rounded-lg border bg-muted/20 p-3">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <p className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
                          {t("computeCatalog.folders.bulkTitle")}
                        </p>
                        <span className="text-[11px] text-muted-foreground">
                          {t("computeCatalog.folders.bulkHint")}
                        </span>
                      </div>
                      <div className="grid gap-3 sm:grid-cols-2">
                        <Field label={t("computeCatalog.folders.auditReason")} htmlFor="folder-reason">
                          <Input
                            id="folder-reason"
                            value={bulkReason}
                            maxLength={256}
                            onChange={(e) => setBulkReason(e.target.value)}
                          />
                        </Field>
                        <Field label={t("computeCatalog.folders.snapshotPrefix")} htmlFor="folder-snap-prefix">
                          <Input
                            id="folder-snap-prefix"
                            value={snapPrefix}
                            maxLength={64}
                            onChange={(e) => setSnapPrefix(e.target.value)}
                          />
                        </Field>
                      </div>
                      <div className="flex flex-wrap gap-2">
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          disabled={!canOperate || bulkAction.isPending}
                          onClick={() => runBulk("start")}
                        >
                          <Play className="size-3.5" aria-hidden="true" />
                          {t("computeCatalog.folders.startSubtree")}
                        </Button>
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          disabled={!canOperate || bulkAction.isPending}
                          onClick={() => runBulk("shutdown")}
                        >
                          <Square className="size-3.5" aria-hidden="true" />
                          {t("computeCatalog.folders.shutdownSubtree")}
                        </Button>
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          disabled={!canOperate || bulkAction.isPending}
                          onClick={() => runBulk("force_stop")}
                        >
                          <PowerOff className="size-3.5" aria-hidden="true" />
                          {t("computeCatalog.folders.forceStopSubtree")}
                        </Button>
                        <Button
                          type="button"
                          size="sm"
                          variant="secondary"
                          disabled={!canOperate || bulkAction.isPending}
                          onClick={() => runBulk("snapshot")}
                        >
                          <Camera className="size-3.5" aria-hidden="true" />
                          {t("computeCatalog.folders.snapshotSubtree")}
                        </Button>
                      </div>
                      {lastBulkResult && lastBulkResult.folder_id === activeFolder.id ? (
                        <p className="text-xs text-muted-foreground">
                          {t("computeCatalog.folders.lastBulkSummary", {
                            operation: bulkOpLabel(lastBulkResult.operation),
                            queued: lastBulkResult.queued.length,
                            skipped: lastBulkResult.skipped.length,
                            total: lastBulkResult.requested_count,
                          })}
                        </p>
                      ) : null}
                    </div>

                    {canOperate ? (
                      <form
                        className="space-y-3 rounded-lg border p-3"
                        onSubmit={(e) => {
                          e.preventDefault();
                          if (!assignResourceId) return;
                          assignItem.mutate(
                            {
                              folder_id: activeFolder.id,
                              resource_kind: assignKind,
                              resource_id: assignResourceId,
                            },
                            {
                              onSuccess: () => {
                                setAssignResourceId("");
                                toast({
                                  title: t("computeCatalog.folders.placedTitle"),
                                  description: activeFolder.path,
                                });
                              },
                              onError: (err) =>
                                toast({
                                  variant: "destructive",
                                  title: t("computeCatalog.folders.placeFailedTitle"),
                                  description:
                                    err instanceof Error
                                      ? err.message
                                      : t("computeCatalog.folders.placeFailedFallback"),
                                }),
                            }
                          );
                        }}
                      >
                        <p className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">
                          {t("computeCatalog.folders.placeInto", { name: activeFolder.name })}
                        </p>
                        <div className="grid gap-3 sm:grid-cols-2">
                          <Field label={t("computeCatalog.folders.resourceKind")} htmlFor="assign-kind">
                            <Select
                              value={assignKind}
                              onValueChange={(v) => {
                                setAssignKind(v as FolderResourceKind);
                                setAssignResourceId("");
                              }}
                            >
                              <SelectTrigger id="assign-kind">
                                <SelectValue />
                              </SelectTrigger>
                              <SelectContent>
                                <SelectItem value="vm">{t("computeCatalog.folders.kindLabelVm")}</SelectItem>
                                <SelectItem value="template">{t("computeCatalog.folders.kindLabelTemplate")}</SelectItem>
                                <SelectItem value="vapp">{t("computeCatalog.folders.kindLabelVapp")}</SelectItem>
                              </SelectContent>
                            </Select>
                          </Field>
                          <Field label={t("computeCatalog.folders.resourceLabel")} htmlFor="assign-resource">
                            <ResourceSelect
                              value={assignResourceId}
                              onValueChange={setAssignResourceId}
                              id="assign-resource"
                              placeholder={t("computeCatalog.folders.chooseItemPlaceholder")}
                              title={t("computeCatalog.folders.resourceLabel")}
                              options={candidateResources.map((res) => ({
                                value: res.id,
                                label: placedKeys.has(`${assignKind}:${res.id}`)
                                  ? t("computeCatalog.folders.itemMoveLabel", { label: res.label })
                                  : res.label,
                              }))}
                            />
                          </Field>
                        </div>
                        <Button type="submit" size="sm" disabled={!assignResourceId || assignItem.isPending}>
                          {t("computeCatalog.folders.placeSubmit")}
                        </Button>
                      </form>
                    ) : null}
                  </CardContent>
                </Card>
              </>
            ) : null}
          </div>
        </div>
      )}

      <Dialog open={editorOpen} onOpenChange={setEditorOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {editingFolder ? t("computeCatalog.folders.renameOrMove") : t("computeCatalog.folders.createTitle")}
            </DialogTitle>
            <DialogDescription>{t("computeCatalog.folders.editorDesc")}</DialogDescription>
          </DialogHeader>
          <form className="space-y-4" onSubmit={handleSaveFolder}>
            <Field label={t("computeCatalog.folders.folderNameLabel")} htmlFor="fld-name" required>
              <Input
                id="fld-name"
                value={folderName}
                maxLength={128}
                placeholder={t("computeCatalog.folders.folderNamePlaceholder")}
                onChange={(e) => setFolderName(e.target.value)}
              />
            </Field>
            {!editingFolder ? (
              <Field label={t("computeCatalog.folders.allowedKindLabel")} htmlFor="fld-kind">
                <Select value={folderKind} onValueChange={(v) => setFolderKind(v as FolderKind)}>
                  <SelectTrigger id="fld-kind">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {FOLDER_KINDS.map((kind) => (
                      <SelectItem key={kind} value={kind}>
                        {folderKindLabel(kind)}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>
            ) : null}
            <Field label={t("computeCatalog.folders.parentFolderLabel")} htmlFor="fld-parent">
              <ResourceSelect
                value={folderParentId}
                onValueChange={setFolderParentId}
                id="fld-parent"
                title={t("computeCatalog.folders.parentFolderLabel")}
                options={[
                  { value: "__root__", label: t("computeCatalog.folders.projectRootOption") },
                  ...folders
                    .filter((f) => f.id !== editingFolder?.id)
                    .map((f) => ({ value: f.id, label: f.path })),
                ]}
              />
            </Field>
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setEditorOpen(false)}>
                {t("common.cancel")}
              </Button>
              <Button type="submit" disabled={!folderName.trim() || createFolder.isPending || updateFolder.isPending}>
                {editingFolder ? t("common.saveChanges") : t("computeCatalog.folders.createSubmit")}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  );
}
