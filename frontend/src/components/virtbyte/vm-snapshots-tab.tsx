"use client";

import * as React from "react";
import { Camera, CornerDownRight, GitBranch, RotateCcw, Trash2 } from "lucide-react";
import type { ManagedVm, SnapshotView } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useToast } from "@/hooks/use-toast";
import { useChangeSnapshot, useDeleteAllSnapshots, useSnapshots } from "@/queries/snapshots";
import { CheckboxRow, Field } from "./form-bits";
import { useI18n } from "./i18n-provider";
import { StatusBadge } from "./status-badge";

interface TreeEntry {
  snapshot: SnapshotView;
  depth: number;
}

function buildSnapshotTree(snapshots: SnapshotView[]): TreeEntry[] {
  const byId = new Map(snapshots.map((snap) => [snap.id, snap]));
  const childrenMap = new Map<string | null, SnapshotView[]>();

  for (const snap of snapshots) {
    const parentKey = snap.parent_id && byId.has(snap.parent_id) ? snap.parent_id : null;
    const group = childrenMap.get(parentKey) ?? [];
    group.push(snap);
    childrenMap.set(parentKey, group);
  }

  const ordered: TreeEntry[] = [];
  const visited = new Set<string>();

  function visit(snap: SnapshotView, depth: number) {
    if (visited.has(snap.id)) {
      return;
    }
    visited.add(snap.id);
    ordered.push({ snapshot: snap, depth });
    for (const child of childrenMap.get(snap.id) ?? []) {
      visit(child, depth + 1);
    }
  }

  for (const root of childrenMap.get(null) ?? []) {
    visit(root, 0);
  }
  for (const snap of snapshots) {
    if (!visited.has(snap.id)) {
      visit(snap, 0);
    }
  }

  return ordered;
}

export function VmSnapshotsTab({ projectId, vm }: { projectId: string; vm: ManagedVm }) {
  const { t } = useI18n();
  const snapshots = useSnapshots(projectId, vm.id);
  const run = useChangeSnapshot(projectId, vm);
  const deleteAll = useDeleteAllSnapshots(projectId, vm);
  const [name, setName] = React.useState("");
  const [description, setDescription] = React.useState("");
  const [live, setLive] = React.useState(false);
  const [includeMemory, setIncludeMemory] = React.useState(false);
  const [quiesce, setQuiesce] = React.useState(false);
  const [reverting, setReverting] = React.useState<SnapshotView | null>(null);
  const [typed, setTyped] = React.useState("");
  const { toast } = useToast();

  const entries = React.useMemo(() => buildSnapshotTree(snapshots.data ?? []), [snapshots.data]);
  const hasDeletable = entries.some((e) => e.snapshot.state === "READY" || e.snapshot.state === "FAILED");

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 text-xs text-muted-foreground">
          <GitBranch className="size-3.5" aria-hidden="true" />
          <span>
            {entries.length === 1
              ? t("vmOps.snapshots.countOne")
              : t("vmOps.snapshots.countMany", { count: entries.length })}
          </span>
        </div>
        {hasDeletable ? (
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={deleteAll.isPending || run.isPending}
            onClick={() =>
              deleteAll.mutate(undefined, {
                onSuccess: (res) => {
                  toast({
                    title: res.queued
                      ? t("vmOps.snapshots.consolidationQueued")
                      : t("vmOps.snapshots.failedCleaned"),
                    description: t("vmOps.snapshots.deleteAllSummary", {
                      removed: res.removed_failed_count,
                      remaining: res.remaining_count,
                    }),
                  });
                },
              })
            }
          >
            <Trash2 className="size-3.5" aria-hidden="true" />
            {t("vmOps.snapshots.deleteAllButton")}
          </Button>
        ) : null}
      </div>

      {entries.length > 0 ? (
        <div className="divide-y rounded-lg border">
          {entries.map(({ snapshot: snap, depth }) => (
            <div
              key={snap.id}
              className={`flex items-center justify-between gap-3 p-3 ${
                snap.is_current ? "bg-primary/5" : ""
              }`}
            >
              <div className="min-w-0 flex items-start gap-2" style={{ paddingLeft: `${depth * 18}px` }}>
                {depth > 0 ? (
                  <CornerDownRight className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
                ) : null}
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="truncate text-sm font-medium">{snap.name}</span>
                    <StatusBadge status={snap.state} />
                    {snap.is_current ? <Badge variant="default">{t("vmOps.snapshots.currentBadge")}</Badge> : null}
                    {snap.live ? <Badge variant="secondary">{t("vmOps.snapshots.liveBadge")}</Badge> : null}
                    {snap.include_memory ? <Badge variant="outline">{t("vmOps.snapshots.ramBadge")}</Badge> : null}
                  </div>
                  <p className="text-xs text-muted-foreground">
                    {snap.vcpus} {t("units.vcpu")} · {snap.memory_mib} {t("units.mib")}{" "}
                    {snap.description ? `· ${snap.description}` : ""}
                  </p>
                  {snap.error ? <p className="text-xs text-destructive">{snap.error}</p> : null}
                </div>
              </div>
              <div className="flex shrink-0 items-center gap-1.5">
                {snap.state === "READY" ? (
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => {
                      setReverting(reverting?.id === snap.id ? null : snap);
                      setTyped("");
                    }}
                  >
                    <RotateCcw className="size-3.5" aria-hidden="true" />
                    {t("vmOps.snapshots.revertButton")}
                  </Button>
                ) : null}
                {snap.state === "READY" || snap.state === "FAILED" ? (
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    disabled={run.isPending}
                    onClick={() =>
                      run.mutate(
                        { kind: "delete", snapshot: snap },
                        {
                          onSuccess: () =>
                            toast({ title: t("vmOps.snapshots.deleteQueued"), description: snap.name }),
                        }
                      )
                    }
                  >
                    <Trash2 className="size-3.5" aria-hidden="true" />
                  </Button>
                ) : null}
              </div>
            </div>
          ))}
        </div>
      ) : (
        <p className="rounded-lg border bg-muted/30 p-4 text-xs text-muted-foreground">
          {t("vmOps.snapshots.emptyState")}
        </p>
      )}

      {reverting ? (
        <form
          className="space-y-3 rounded-lg border border-destructive/30 bg-destructive/5 p-3"
          onSubmit={(e) => {
            e.preventDefault();
            run.mutate(
              { kind: "revert", snapshot: reverting, confirmationName: typed },
              {
                onSuccess: () => {
                  toast({ title: t("vmOps.snapshots.revertQueued"), description: reverting.name });
                  setReverting(null);
                  setTyped("");
                },
              }
            );
          }}
        >
          <p className="text-xs">
            {t("vmOps.snapshots.revertConfirmPrefix")}
            <strong>{reverting.name}</strong>
            {t("vmOps.snapshots.revertConfirmSuffix", { vm: vm.display_name })}
          </p>
          <Input value={typed} placeholder={reverting.name} onChange={(e) => setTyped(e.target.value)} />
          <div className="flex gap-2">
            <Button type="submit" variant="destructive" size="sm" disabled={typed !== reverting.name || run.isPending}>
              {t("vmOps.snapshots.confirmRevert")}
            </Button>
            <Button type="button" variant="outline" size="sm" onClick={() => setReverting(null)}>
              {t("common.cancel")}
            </Button>
          </div>
        </form>
      ) : null}

      <form
        className="space-y-4 rounded-xl border bg-card p-5"
        onSubmit={(e) => {
          e.preventDefault();
          run.mutate(
            {
              kind: "create",
              name: name.trim(),
              description: description.trim() || null,
              live,
              includeMemory: live ? includeMemory : false,
              quiesce,
            },
            {
              onSuccess: () => {
                toast({ title: t("vmOps.snapshots.createQueued"), description: name.trim() });
                setName("");
                setDescription("");
              },
            }
          );
        }}
      >
        <p className="text-sm font-medium text-foreground">{t("vmOps.snapshots.newTitle")}</p>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label={t("vmOps.snapshots.nameLabel")} htmlFor="snap-name" required>
            <Input
              id="snap-name"
              value={name}
              maxLength={128}
              placeholder={t("vmOps.snapshots.namePlaceholder")}
              onChange={(e) => setName(e.target.value)}
            />
          </Field>
          <Field label={t("common.description")} htmlFor="snap-desc">
            <Input
              id="snap-desc"
              value={description}
              maxLength={512}
              placeholder={t("vmOps.snapshots.descPlaceholder")}
              onChange={(e) => setDescription(e.target.value)}
            />
          </Field>
        </div>

        <div className="space-y-2 rounded-lg border bg-muted/20 p-3">
          <CheckboxRow
            id="snap-live"
            checked={live}
            onCheckedChange={(checked) => {
              setLive(checked);
              if (!checked) {
                setIncludeMemory(false);
              }
            }}
            label={t("vmOps.snapshots.liveCheckbox")}
          />
          <div className="flex items-center gap-2.5">
            <Checkbox
              id="snap-ram"
              checked={live && includeMemory}
              disabled={!live}
              onCheckedChange={(checked) => setIncludeMemory(checked === true)}
            />
            <Label
              htmlFor="snap-ram"
              className={`text-sm font-normal ${live ? "cursor-pointer text-foreground" : "text-muted-foreground"}`}
            >
              {t("vmOps.snapshots.memoryCheckbox")}
            </Label>
          </div>
          <CheckboxRow
            id="snap-quiesce"
            checked={quiesce}
            onCheckedChange={(checked) => setQuiesce(checked)}
            label={t("vmOps.snapshots.quiesceCheckbox")}
          />
        </div>

        <Button type="submit" size="sm" disabled={!name.trim() || run.isPending}>
          <Camera className="size-3.5" aria-hidden="true" />
          {t("vmOps.snapshots.takeButton")}
        </Button>
      </form>

      {run.isError ? (
        <p className="text-xs text-destructive" role="alert">
          {run.error.message}
        </p>
      ) : null}
      {deleteAll.isError ? (
        <p className="text-xs text-destructive" role="alert">
          {deleteAll.error.message}
        </p>
      ) : null}
    </div>
  );
}
