"use client";

import * as React from "react";
import { Plus, Tags, X } from "lucide-react";
import type { TagAssignmentView, TagCategoryView, TagResourceKind } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { useToast } from "@/hooks/use-toast";
import { cn } from "@/lib/utils";
import { useAssignTag, useUnassignTag } from "@/queries/vsphere";
import { useI18n } from "./i18n-provider";

const TAG_COLOR_CLASSES: Record<string, string> = {
  indigo: "border-indigo-500/30 bg-indigo-500/10 text-indigo-700 dark:text-indigo-300",
  emerald: "border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
  amber: "border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300",
  rose: "border-rose-500/30 bg-rose-500/10 text-rose-700 dark:text-rose-300",
  sky: "border-sky-500/30 bg-sky-500/10 text-sky-700 dark:text-sky-300",
  violet: "border-violet-500/30 bg-violet-500/10 text-violet-700 dark:text-violet-300",
  teal: "border-teal-500/30 bg-teal-500/10 text-teal-700 dark:text-teal-300",
  slate: "border-slate-500/30 bg-slate-500/10 text-slate-700 dark:text-slate-300",
};

export function TagChip({
  categoryName,
  tagName,
  color,
  onRemove,
  removing = false,
}: {
  categoryName: string;
  tagName: string;
  color: string;
  onRemove?: () => void;
  removing?: boolean;
}) {
  const { t } = useI18n();
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium",
        TAG_COLOR_CLASSES[color] ?? TAG_COLOR_CLASSES.indigo
      )}
    >
      <span className="opacity-75">{categoryName}:</span>
      <span>{tagName}</span>
      {onRemove ? (
        <button
          type="button"
          onClick={onRemove}
          disabled={removing}
          aria-label={t("coreUi.tags.removeAria", { category: categoryName, tag: tagName })}
          className="ml-0.5 cursor-pointer rounded-full p-0.5 opacity-70 hover:bg-black/10 hover:opacity-100 dark:hover:bg-white/10"
        >
          <X className="size-2.5" aria-hidden="true" />
        </button>
      ) : null}
    </span>
  );
}

export function ResourceTagBar({
  projectId,
  resourceKind,
  resourceId,
  assignments,
  categories,
  canEdit,
}: {
  projectId: string;
  resourceKind: TagResourceKind;
  resourceId: string;
  assignments: TagAssignmentView[];
  categories: TagCategoryView[];
  canEdit: boolean;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const [open, setOpen] = React.useState(false);
  const assignTag = useAssignTag(projectId);
  const unassignTag = useUnassignTag(projectId);

  const attachedIds = new Set(assignments.map((a) => a.tag_id));
  const compatibleCategories = categories.filter(
    (c) => c.associable_types.length === 0 || c.associable_types.includes(resourceKind)
  );

  const handleAssign = (tagId: string) => {
    assignTag.mutate(
      { tag_id: tagId, resource_kind: resourceKind, resource_id: resourceId, replace_single: true },
      {
        onSuccess: () => setOpen(false),
        onError: (err) =>
          toast({ variant: "destructive", title: t("coreUi.tags.attachError"), description: err.message }),
      }
    );
  };

  return (
    <div className="flex flex-wrap items-center gap-1">
      {assignments.map((assignment) => (
        <TagChip
          key={assignment.id}
          categoryName={assignment.category_name}
          tagName={assignment.tag_name}
          color={assignment.color}
          removing={unassignTag.isPending}
          onRemove={
            canEdit
              ? () =>
                  unassignTag.mutate(assignment.id, {
                    onError: (err) =>
                      toast({ variant: "destructive", title: t("coreUi.tags.removeError"), description: err.message }),
                  })
              : undefined
          }
        />
      ))}

      {canEdit ? (
        <Popover open={open} onOpenChange={setOpen}>
          <PopoverTrigger asChild>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="h-5 gap-1 rounded-full border border-dashed px-2 text-[11px] text-muted-foreground hover:text-foreground"
            >
              <Plus className="size-2.5" aria-hidden="true" />
              {t("coreUi.tags.tagButton")}
            </Button>
          </PopoverTrigger>
          <PopoverContent align="start" className="w-64 p-3">
            <div className="mb-2 flex items-center gap-1.5 text-xs font-semibold">
              <Tags className="size-3.5 text-primary" aria-hidden="true" />
              {t("coreUi.tags.attachTitle")}
            </div>
            {compatibleCategories.length === 0 ? (
              <p className="text-xs text-muted-foreground">
                {t("coreUi.tags.noCategories", { kind: resourceKind })}
              </p>
            ) : (
              <div className="max-h-60 space-y-2.5 overflow-y-auto pr-1">
                {compatibleCategories.map((category) => (
                  <div key={category.id} className="space-y-1">
                    <p className="text-[11px] font-medium text-muted-foreground">
                      {category.name}{" "}
                      {category.cardinality === "single" ? `(${t("coreUi.tags.singleCardinality")})` : ""}
                    </p>
                    {(category.tags ?? []).length === 0 ? (
                      <p className="text-[11px] text-muted-foreground/70">{t("coreUi.tags.emptyCategory")}</p>
                    ) : (
                      <div className="flex flex-wrap gap-1">
                        {(category.tags ?? []).map((tag) => {
                          const selected = attachedIds.has(tag.id);
                          return (
                            <button
                              key={tag.id}
                              type="button"
                              disabled={selected || assignTag.isPending}
                              onClick={() => handleAssign(tag.id)}
                              className={cn(
                                "cursor-pointer rounded-full border px-2 py-0.5 text-[11px] font-medium transition-opacity",
                                TAG_COLOR_CLASSES[tag.color] ?? TAG_COLOR_CLASSES.indigo,
                                selected ? "cursor-default opacity-45" : "hover:opacity-85"
                              )}
                            >
                              {tag.name}
                            </button>
                          );
                        })}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </PopoverContent>
        </Popover>
      ) : null}
    </div>
  );
}
