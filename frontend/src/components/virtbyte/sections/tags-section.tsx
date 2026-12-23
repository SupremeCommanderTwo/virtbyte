"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import { Camera, Loader2, Play, Plus, PowerOff, Square, Tags, Trash2 } from "lucide-react";
import type { BulkTagVmActionResult, TagCategoryView, TagColor, TagResourceKind } from "@/api/types";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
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
import { Switch } from "@/components/ui/switch";
import { useToast } from "@/hooks/use-toast";
import { useManagedVms } from "@/queries/compute";
import {
  useAssignTag,
  useBulkTagVmAction,
  useCreateTag,
  useCreateTagCategory,
  useDeleteTag,
  useDeleteTagCategory,
  useTagAssignments,
  useTagCategories,
  useUnassignTag,
} from "@/queries/vsphere";
import type { MessageKey } from "@/lib/i18n";
import { QueryErrorState } from "@/components/virtbyte/query-error-state";
import { EmptyState } from "../empty-state";
import { Field } from "../form-bits";
import { useI18n } from "../i18n-provider";
import { SectionHeader } from "../section-header";
import { TagChip } from "../tag-badge";

const TAG_COLORS: TagColor[] = ["indigo", "emerald", "amber", "rose", "sky", "violet", "teal", "slate"];
const RESOURCE_TYPE_OPTIONS: { kind: TagResourceKind; labelKey: MessageKey }[] = [
  { kind: "vm", labelKey: "computeCatalog.tags.resTypeVm" },
  { kind: "vapp", labelKey: "computeCatalog.tags.resTypeVapp" },
  { kind: "disk", labelKey: "computeCatalog.tags.resTypeDisk" },
  { kind: "node", labelKey: "computeCatalog.tags.resTypeNode" },
  { kind: "storage_pool", labelKey: "computeCatalog.tags.resTypeStoragePool" },
  { kind: "network", labelKey: "computeCatalog.tags.resTypeNetwork" },
];

export function TagsSection({
  projectId,
  admin,
  canOperate,
}: {
  projectId: string;
  admin: boolean;
  canOperate: boolean;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const categoriesQuery = useTagCategories(projectId);
  const assignmentsQuery = useTagAssignments(projectId);
  const vmsQuery = useManagedVms(projectId);

  const createCategory = useCreateTagCategory(projectId);
  const deleteCategory = useDeleteTagCategory(projectId);
  const createTag = useCreateTag(projectId);
  const deleteTag = useDeleteTag(projectId);
  const assignTag = useAssignTag(projectId);
  const unassignTag = useUnassignTag(projectId);
  const bulkVmAction = useBulkTagVmAction(projectId);

  const [catOpen, setCatOpen] = React.useState(false);
  const [catName, setCatName] = React.useState("");
  const [catDesc, setCatDesc] = React.useState("");
  const [catCardinality, setCatCardinality] = React.useState<"single" | "multiple">("multiple");
  const [catTypes, setCatTypes] = React.useState<TagResourceKind[]>(["vm", "vapp"]);
  const [catGlobal, setCatGlobal] = React.useState(false);

  const [tagCategory, setTagCategory] = React.useState<TagCategoryView | null>(null);
  const [tagName, setTagName] = React.useState("");
  const [tagColor, setTagColor] = React.useState<TagColor>("indigo");
  const [tagDesc, setTagDesc] = React.useState("");

  const [selectedTagId, setSelectedTagId] = React.useState("");
  const [assignVmId, setAssignVmId] = React.useState("");
  const [lastBulkResult, setLastBulkResult] = React.useState<BulkTagVmActionResult | null>(null);

  const categories = React.useMemo(() => categoriesQuery.data ?? [], [categoriesQuery.data]);
  const allTags = React.useMemo(() => categories.flatMap((c) => c.tags ?? []), [categories]);
  const activeTagId = selectedTagId && allTags.some((t) => t.id === selectedTagId) ? selectedTagId : (allTags[0]?.id ?? "");
  const activeTag = allTags.find((t) => t.id === activeTagId) ?? null;

  const assignments = assignmentsQuery.data ?? [];
  const vms = React.useMemo(() => (vmsQuery.data ?? []).filter((vm) => vm.deleted_at_unix_ms == null), [vmsQuery.data]);
  const vmById = React.useMemo(() => new Map(vms.map((vm) => [vm.id, vm])), [vms]);
  const selectedAssignments = assignments.filter((a) => a.tag_id === activeTagId);
  const targetVmId = assignVmId && vms.some((v) => v.id === assignVmId) ? assignVmId : (vms[0]?.id ?? "");

  const tagOpLabel = (op: string) => {
    if (op === "start") return t("computeCatalog.tags.opStart");
    if (op === "shutdown") return t("computeCatalog.tags.opShutdown");
    if (op === "force_stop") return t("computeCatalog.tags.opForceStop");
    if (op === "snapshot") return t("computeCatalog.tags.opSnapshot");
    return op;
  };

  const tagColorLabel = (color: TagColor) => {
    const map: Record<TagColor, MessageKey> = {
      indigo: "computeCatalog.tags.colorIndigo",
      emerald: "computeCatalog.tags.colorEmerald",
      amber: "computeCatalog.tags.colorAmber",
      rose: "computeCatalog.tags.colorRose",
      sky: "computeCatalog.tags.colorSky",
      violet: "computeCatalog.tags.colorViolet",
      teal: "computeCatalog.tags.colorTeal",
      slate: "computeCatalog.tags.colorSlate",
    };
    return t(map[color]);
  };

  const handleCreateCategory = () => {
    createCategory.mutate(
      {
        name: catName,
        description: catDesc,
        cardinality: catCardinality,
        associable_types: catTypes,
        global_scope: admin && catGlobal,
      },
      {
        onSuccess: () => {
          toast({ title: t("computeCatalog.tags.categoryCreated") });
          setCatName("");
          setCatDesc("");
          setCatGlobal(false);
          setCatOpen(false);
        },
        onError: (err) =>
          toast({
            variant: "destructive",
            title: t("computeCatalog.tags.categoryCreateError"),
            description: err instanceof Error ? err.message : t("computeCatalog.tags.errorFallback"),
          }),
      }
    );
  };

  const handleCreateTag = () => {
    if (!tagCategory) return;
    createTag.mutate(
      { categoryId: tagCategory.id, body: { name: tagName, color: tagColor, description: tagDesc } },
      {
        onSuccess: (created) => {
          toast({ title: t("computeCatalog.tags.tagCreated", { name: created.name }) });
          setSelectedTagId(created.id);
          setTagName("");
          setTagDesc("");
          setTagCategory(null);
        },
        onError: (err) =>
          toast({
            variant: "destructive",
            title: t("computeCatalog.tags.tagCreateError"),
            description: err instanceof Error ? err.message : t("computeCatalog.tags.errorFallback"),
          }),
      }
    );
  };

  const runBulkAction = (operation: "start" | "shutdown" | "force_stop" | "snapshot") => {
    if (!activeTagId) return;
    setLastBulkResult(null);
    bulkVmAction.mutate(
      {
        tagId: activeTagId,
        body: {
          operation,
          reason: t("computeCatalog.tags.bulkReason", { operation }),
          snapshot_name_prefix: activeTag?.name ?? "tag",
        },
      },
      {
        onSuccess: (result) => {
          setLastBulkResult(result);
          toast({
            title: t("computeCatalog.tags.bulkQueuedTitle", { count: result.queued.length }),
            description:
              result.skipped.length > 0
                ? t("computeCatalog.tags.bulkSkippedDesc", { count: result.skipped.length })
                : undefined,
          });
        },
        onError: (err) =>
          toast({
            variant: "destructive",
            title: t("computeCatalog.tags.bulkFailedTitle"),
            description: err instanceof Error ? err.message : t("computeCatalog.tags.errorFallback"),
          }),
      }
    );
  };

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.compute")}
        title={t("nav.sections.tags")}
        description={t("sections.descriptions.tags")}
        actions={
          canOperate ? (
            <Button onClick={() => setCatOpen(true)} className="gap-1.5">
              <Plus className="size-4" aria-hidden="true" />
              {t("computeCatalog.tags.newCategory")}
            </Button>
          ) : null
        }
      />

      <div className="grid gap-6 lg:grid-cols-5">
        <Card className="lg:col-span-2">
          <CardHeader className="border-b pb-4">
            <CardTitle>{t("computeCatalog.tags.categoriesTitle", { count: categories.length })}</CardTitle>
            <CardDescription>{t("computeCatalog.tags.categoriesDesc")}</CardDescription>
          </CardHeader>
          <CardContent className="space-y-4 pt-4">
            {categoriesQuery.isError && <QueryErrorState query={categoriesQuery} />}
            {categoriesQuery.isError && categoriesQuery.data === undefined ? null : categoriesQuery.isLoading ? (
              <div className="flex items-center gap-2 py-8 text-sm text-muted-foreground">
                <Loader2 className="size-4 animate-spin" aria-hidden="true" />
                {t("computeCatalog.tags.loading")}
              </div>
            ) : categories.length === 0 ? (
              <EmptyState
                icon={Tags}
                title={t("computeCatalog.tags.emptyTitle")}
                description={t("computeCatalog.tags.emptyDesc")}
                action={
                  canOperate ? (
                    <Button size="sm" onClick={() => setCatOpen(true)}>
                      <Plus className="size-4" aria-hidden="true" />
                      {t("computeCatalog.tags.createCategory")}
                    </Button>
                  ) : null
                }
              />
            ) : (
              categories.map((category) => {
                const canMutateCategory = canOperate && (category.project_id !== null || admin);
                return (
                  <div key={category.id} className="space-y-2.5 rounded-xl border bg-muted/20 p-3.5">
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-medium text-foreground">{category.name}</span>
                          <Badge variant="outline" className="text-[10px]">
                            {category.cardinality === "single"
                              ? t("computeCatalog.tags.cardinalitySingle")
                              : t("computeCatalog.tags.cardinalityMultiple")}
                          </Badge>
                          {category.project_id === null ? (
                            <Badge variant="secondary" className="text-[10px]">
                              {t("computeCatalog.tags.globalBadge")}
                            </Badge>
                          ) : null}
                        </div>
                        {category.description ? (
                          <p className="mt-0.5 text-xs text-muted-foreground">{category.description}</p>
                        ) : null}
                        <p className="mt-1 text-[11px] text-muted-foreground">
                          {t("computeCatalog.tags.appliesTo", { types: category.associable_types.join(", ") })}
                        </p>
                      </div>
                      {canMutateCategory ? (
                        <div className="flex shrink-0 items-center gap-1">
                          <Button
                            variant="outline"
                            size="sm"
                            className="h-7 gap-1 px-2 text-xs"
                            onClick={() => setTagCategory(category)}
                          >
                            <Plus className="size-3" aria-hidden="true" />
                            {t("computeCatalog.tags.addTagButton")}
                          </Button>
                          <Button
                            variant="ghost"
                            size="icon"
                            className="size-7 text-muted-foreground hover:text-destructive"
                            aria-label={t("computeCatalog.tags.deleteCategoryAria", { name: category.name })}
                            onClick={() =>
                              deleteCategory.mutate(category.id, {
                                onError: (err) =>
                                  toast({
                                    variant: "destructive",
                                    title: t("computeCatalog.tags.categoryDeleteError"),
                                    description:
                                      err instanceof Error ? err.message : t("computeCatalog.tags.errorFallback"),
                                  }),
                              })
                            }
                          >
                            <Trash2 className="size-3.5" aria-hidden="true" />
                          </Button>
                        </div>
                      ) : null}
                    </div>

                    {(category.tags ?? []).length === 0 ? (
                      <p className="text-xs text-muted-foreground">{t("computeCatalog.tags.noTagsInCategory")}</p>
                    ) : (
                      <div className="flex flex-wrap gap-1.5">
                        {(category.tags ?? []).map((tag) => {
                          const isSelected = tag.id === activeTagId;
                          return (
                            <div
                              key={tag.id}
                              className={`inline-flex items-center gap-1 rounded-full ${isSelected ? "ring-2 ring-primary ring-offset-1" : ""}`}
                            >
                              <button type="button" onClick={() => setSelectedTagId(tag.id)} className="cursor-pointer">
                                <TagChip
                                  categoryName={category.name}
                                  tagName={`${tag.name} (${tag.assigned_count})`}
                                  color={tag.color}
                                  onRemove={
                                    canMutateCategory
                                      ? () =>
                                          deleteTag.mutate(tag.id, {
                                            onError: (err) =>
                                              toast({
                                                variant: "destructive",
                                                title: t("computeCatalog.tags.tagDeleteError"),
                                                description:
                                                  err instanceof Error
                                                    ? err.message
                                                    : t("computeCatalog.tags.errorFallback"),
                                              }),
                                          })
                                      : undefined
                                  }
                                />
                              </button>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </CardContent>
        </Card>

        <Card className="lg:col-span-3">
          <CardHeader className="border-b pb-4">
            <CardTitle>
              {activeTag
                ? `${activeTag.category_name ?? t("computeCatalog.tags.tagFallback")}: ${activeTag.name}`
                : t("computeCatalog.tags.workspaceTitle")}
            </CardTitle>
            <CardDescription>
              {activeTag
                ? t("computeCatalog.tags.workspaceDescActive", { count: selectedAssignments.length })
                : t("computeCatalog.tags.workspaceDescEmpty")}
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-5 pt-4">
            {!activeTag ? (
              <p className="py-8 text-center text-sm text-muted-foreground">
                {t("computeCatalog.tags.workspaceEmptyBody")}
              </p>
            ) : (
              <>
                {canOperate ? (
                  <div className="space-y-3 rounded-xl border bg-muted/20 p-4">
                    <p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                      {t("computeCatalog.tags.bulkHeading")}
                    </p>
                    <div className="flex flex-wrap gap-2">
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={bulkVmAction.isPending}
                        onClick={() => runBulkAction("start")}
                        className="gap-1.5"
                      >
                        <Play className="size-3.5" aria-hidden="true" />
                        {t("computeCatalog.tags.startAll")}
                      </Button>
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={bulkVmAction.isPending}
                        onClick={() => runBulkAction("shutdown")}
                        className="gap-1.5"
                      >
                        <Square className="size-3.5" aria-hidden="true" />
                        {t("computeCatalog.tags.shutdownAll")}
                      </Button>
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={bulkVmAction.isPending}
                        onClick={() => runBulkAction("snapshot")}
                        className="gap-1.5"
                      >
                        <Camera className="size-3.5" aria-hidden="true" />
                        {t("computeCatalog.tags.snapshotAll")}
                      </Button>
                      <Button
                        size="sm"
                        variant="destructive"
                        disabled={bulkVmAction.isPending}
                        onClick={() => runBulkAction("force_stop")}
                        className="gap-1.5"
                      >
                        <PowerOff className="size-3.5" aria-hidden="true" />
                        {t("computeCatalog.tags.forceStopAll")}
                      </Button>
                    </div>

                    {lastBulkResult ? (
                      <Alert>
                        <AlertTitle>
                          {t("computeCatalog.tags.bulkResultTitle", {
                            operation: tagOpLabel(lastBulkResult.operation),
                            queued: lastBulkResult.queued.length,
                            skipped: lastBulkResult.skipped.length,
                          })}
                        </AlertTitle>
                        {lastBulkResult.skipped.length > 0 ? (
                          <AlertDescription className="mt-1 space-y-0.5 text-xs">
                            {lastBulkResult.skipped.map((item) => (
                              <div key={item.vm_id}>
                                <span className="font-medium">{item.vm_name}:</span> {item.reason}
                              </div>
                            ))}
                          </AlertDescription>
                        ) : null}
                      </Alert>
                    ) : null}
                  </div>
                ) : null}

                {canOperate && vms.length > 0 ? (
                  <div className="flex flex-wrap items-end gap-2 rounded-xl border p-3.5">
                    <div className="min-w-48 flex-1">
                      <Field label={t("computeCatalog.tags.quickAttachLabel")}>
                        <ResourceSelect
                          value={targetVmId}
                          onValueChange={setAssignVmId}
                          className="w-full"
                          placeholder={t("computeCatalog.tags.chooseVmPlaceholder")}
                          title={t("computeCatalog.tags.quickAttachLabel")}
                          options={vms.map((vm) => ({
                            value: vm.id,
                            label: `${vm.display_name} (${vm.observed_state})`,
                            filters: { [t("workloads.colNode")]: vm.node_name, [t("common.status")]: vm.observed_state ?? t("common.unknown") },
                            keywords: [vm.libvirt_uuid, vm.name],
                          }))}
                        />
                      </Field>
                    </div>
                    <Button
                      size="sm"
                      disabled={!targetVmId || assignTag.isPending}
                      onClick={() =>
                        assignTag.mutate(
                          { tag_id: activeTag.id, resource_kind: "vm", resource_id: targetVmId, replace_single: true },
                          {
                            onSuccess: () => toast({ title: t("computeCatalog.tags.tagAttached") }),
                            onError: (err) =>
                              toast({
                                variant: "destructive",
                                title: t("computeCatalog.tags.tagAttachError"),
                                description:
                                  err instanceof Error ? err.message : t("computeCatalog.tags.errorFallback"),
                              }),
                          }
                        )
                      }
                    >
                      {t("computeCatalog.tags.attachTag")}
                    </Button>
                  </div>
                ) : null}

                <div className="space-y-2">
                  <p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                    {t("computeCatalog.tags.assignedResources", { count: selectedAssignments.length })}
                  </p>
                  {selectedAssignments.length === 0 ? (
                    <p className="rounded-lg border border-dashed p-4 text-center text-xs text-muted-foreground">
                      {t("computeCatalog.tags.noAssignedResources")}
                    </p>
                  ) : (
                    <div className="space-y-1.5">
                      {selectedAssignments.map((assignment) => {
                        const vm = assignment.resource_kind === "vm" ? vmById.get(assignment.resource_id) : null;
                        return (
                          <div
                            key={assignment.id}
                            className="flex items-center justify-between gap-3 rounded-lg border px-3 py-2 text-sm"
                          >
                            <div className="min-w-0">
                              <div className="flex items-center gap-2">
                                <Badge variant="outline" className="text-[10px] uppercase">
                                  {assignment.resource_kind}
                                </Badge>
                                <span className="truncate font-medium">
                                  {vm ? vm.display_name : assignment.resource_id}
                                </span>
                                {vm ? (
                                  <span className="text-xs text-muted-foreground">({vm.observed_state})</span>
                                ) : null}
                              </div>
                            </div>
                            {canOperate ? (
                              <Button
                                variant="ghost"
                                size="sm"
                                className="h-7 text-xs text-muted-foreground hover:text-destructive"
                                onClick={() => unassignTag.mutate(assignment.id)}
                              >
                                {t("computeCatalog.tags.detach")}
                              </Button>
                            ) : null}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              </>
            )}
          </CardContent>
        </Card>
      </div>

      <Dialog open={catOpen} onOpenChange={setCatOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t("computeCatalog.tags.catDialogTitle")}</DialogTitle>
            <DialogDescription>{t("computeCatalog.tags.catDialogDesc")}</DialogDescription>
          </DialogHeader>
          <div className="space-y-4">
            <Field label={t("computeCatalog.tags.catNameLabel")} required>
              <Input
                value={catName}
                onChange={(e) => setCatName(e.target.value)}
                placeholder={t("computeCatalog.tags.catNamePlaceholder")}
              />
            </Field>
            <Field label={t("common.description")}>
              <Input
                value={catDesc}
                onChange={(e) => setCatDesc(e.target.value)}
                placeholder={t("computeCatalog.tags.catDescPlaceholder")}
              />
            </Field>
            <Field label={t("computeCatalog.tags.cardinalityLabel")}>
              <Select value={catCardinality} onValueChange={(v) => setCatCardinality(v as "single" | "multiple")}>
                <SelectTrigger className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="multiple">{t("computeCatalog.tags.cardinalityManyOption")}</SelectItem>
                  <SelectItem value="single">{t("computeCatalog.tags.cardinalityOneOption")}</SelectItem>
                </SelectContent>
              </Select>
            </Field>
            <Field label={t("computeCatalog.tags.associableTypesLabel")}>
              <div className="grid gap-2 sm:grid-cols-2">
                {RESOURCE_TYPE_OPTIONS.map((opt) => {
                  const checked = catTypes.includes(opt.kind);
                  return (
                    <label key={opt.kind} className="flex cursor-pointer items-center gap-2 rounded-md border px-2.5 py-1.5 text-xs">
                      <Checkbox
                        checked={checked}
                        onCheckedChange={(next) =>
                          setCatTypes(next === true ? [...catTypes, opt.kind] : catTypes.filter((k) => k !== opt.kind))
                        }
                      />
                      {t(opt.labelKey)}
                    </label>
                  );
                })}
              </div>
            </Field>
            {admin ? (
              <label className="flex cursor-pointer items-center justify-between rounded-lg border p-3 text-sm">
                <div>
                  <p className="font-medium">{t("computeCatalog.tags.globalCategoryLabel")}</p>
                  <p className="text-xs text-muted-foreground">{t("computeCatalog.tags.globalCategoryDesc")}</p>
                </div>
                <Switch checked={catGlobal} onCheckedChange={setCatGlobal} />
              </label>
            ) : null}
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setCatOpen(false)}>
              {t("common.cancel")}
            </Button>
            <Button
              disabled={!catName.trim() || catTypes.length === 0 || createCategory.isPending}
              onClick={handleCreateCategory}
            >
              {t("computeCatalog.tags.createCategory")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={Boolean(tagCategory)} onOpenChange={(open) => !open && setTagCategory(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t("computeCatalog.tags.tagDialogTitle", { category: tagCategory?.name ?? "" })}</DialogTitle>
            <DialogDescription>{t("computeCatalog.tags.tagDialogDesc")}</DialogDescription>
          </DialogHeader>
          <div className="space-y-4">
            <Field label={t("computeCatalog.tags.tagNameLabel")} required>
              <Input
                value={tagName}
                onChange={(e) => setTagName(e.target.value)}
                placeholder={t("computeCatalog.tags.tagNamePlaceholder")}
              />
            </Field>
            <Field label={t("computeCatalog.tags.badgeColorLabel")}>
              <Select value={tagColor} onValueChange={(v) => setTagColor(v as TagColor)}>
                <SelectTrigger className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {TAG_COLORS.map((color) => (
                    <SelectItem key={color} value={color}>
                      {tagColorLabel(color)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </Field>
            <Field label={t("common.description")}>
              <Input
                value={tagDesc}
                onChange={(e) => setTagDesc(e.target.value)}
                placeholder={t("computeCatalog.tags.tagDescPlaceholder")}
              />
            </Field>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setTagCategory(null)}>
              {t("common.cancel")}
            </Button>
            <Button disabled={!tagName.trim() || createTag.isPending} onClick={handleCreateTag}>
              {t("computeCatalog.tags.createTag")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
