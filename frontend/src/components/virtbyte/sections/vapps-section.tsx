"use client";

import * as React from "react";
import { ArrowDown, ArrowUp, Camera, Clock, Loader2, Pencil, Play, Plus, Square, Trash2, Workflow } from "lucide-react";
import type { VappExecutionResult, VappMemberInput, VappView } from "@/api/types";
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
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useToast } from "@/hooks/use-toast";
import { useManagedVms } from "@/queries/compute";
import {
  useCreateVapp,
  useDeleteVapp,
  useRunVappAction,
  useUpdateVapp,
  useVappPlan,
  useVapps,
} from "@/queries/vsphere";
import { QueryErrorState } from "@/components/virtbyte/query-error-state";
import { EmptyState } from "../empty-state";
import { Field } from "../form-bits";
import { useI18n } from "../i18n-provider";
import { SectionHeader } from "../section-header";
import { StatusBadge } from "../status-badge";

export function VappsSection({ projectId, canOperate }: { projectId: string; canOperate: boolean }) {
  const { t } = useI18n();
  const { toast } = useToast();
  const vappsQuery = useVapps(projectId);
  const vmsQuery = useManagedVms(projectId);

  const createVapp = useCreateVapp(projectId);
  const updateVapp = useUpdateVapp(projectId);
  const deleteVapp = useDeleteVapp(projectId);
  const runVappAction = useRunVappAction(projectId);

  const [selectedId, setSelectedId] = React.useState("");
  const [planDirection, setPlanDirection] = React.useState<"start" | "stop" | "snapshot">("start");
  const [lastExecution, setLastExecution] = React.useState<VappExecutionResult | null>(null);

  const [editorOpen, setEditorOpen] = React.useState(false);
  const [editingVapp, setEditingVapp] = React.useState<VappView | null>(null);
  const [name, setName] = React.useState("");
  const [description, setDescription] = React.useState("");
  const [shutdownAction, setShutdownAction] = React.useState<"shutdown" | "poweroff">("shutdown");
  const [draftMembers, setDraftMembers] = React.useState<VappMemberInput[]>([]);

  const vapps = React.useMemo(() => vappsQuery.data ?? [], [vappsQuery.data]);
  const vms = React.useMemo(() => (vmsQuery.data ?? []).filter((vm) => vm.deleted_at_unix_ms == null), [vmsQuery.data]);
  const activeVapp = (selectedId ? vapps.find((v) => v.id === selectedId) : vapps[0]) ?? vapps[0] ?? null;

  const planQuery = useVappPlan(projectId, activeVapp?.id ?? "", planDirection);

  const openCreate = () => {
    setEditingVapp(null);
    setName("");
    setDescription("");
    setShutdownAction("shutdown");
    setDraftMembers([]);
    setEditorOpen(true);
  };

  const openEdit = (vapp: VappView) => {
    setEditingVapp(vapp);
    setName(vapp.name);
    setDescription(vapp.description);
    setShutdownAction(vapp.shutdown_action);
    setDraftMembers(
      (vapp.members ?? []).map((m) => ({
        vm_id: m.vm_id,
        boot_order: m.boot_order,
        start_delay_seconds: m.start_delay_seconds,
        stop_delay_seconds: m.stop_delay_seconds,
        wait_for_guest: m.wait_for_guest,
        startup_action: m.startup_action,
      }))
    );
    setEditorOpen(true);
  };

  const toggleVmInDraft = (vmId: string, included: boolean) => {
    if (!included) {
      setDraftMembers((prev) => prev.filter((m) => m.vm_id !== vmId));
      return;
    }
    setDraftMembers((prev) => [
      ...prev,
      {
        vm_id: vmId,
        boot_order: prev.length === 0 ? 1 : Math.max(...prev.map((m) => m.boot_order)) + 1,
        start_delay_seconds: 15,
        stop_delay_seconds: 10,
        wait_for_guest: false,
        startup_action: "power_on",
      },
    ]);
  };

  const patchMember = (vmId: string, patch: Partial<VappMemberInput>) => {
    setDraftMembers((prev) => prev.map((m) => (m.vm_id === vmId ? { ...m, ...patch } : m)));
  };

  const directionLabel = (direction: string) => {
    if (direction === "start") return t("computeCatalog.vapps.dirStart");
    if (direction === "stop") return t("computeCatalog.vapps.dirStop");
    if (direction === "snapshot") return t("computeCatalog.vapps.dirSnapshot");
    return direction;
  };

  const shutdownActionLabel = (action: string) => {
    if (action === "shutdown") return t("computeCatalog.vapps.shutdownActionShutdown");
    if (action === "poweroff") return t("computeCatalog.vapps.shutdownActionPoweroff");
    return action;
  };

  const handleSave = () => {
    if (editingVapp) {
      updateVapp.mutate(
        {
          vappId: editingVapp.id,
          body: { name, description, shutdown_action: shutdownAction, members: draftMembers },
        },
        {
          onSuccess: (saved) => {
            setSelectedId(saved.id);
            setEditorOpen(false);
            toast({ title: t("computeCatalog.vapps.savedTitle", { name: saved.name }) });
          },
          onError: (err) =>
            toast({
              variant: "destructive",
              title: t("computeCatalog.vapps.saveErrorTitle"),
              description: err instanceof Error ? err.message : t("computeCatalog.vapps.saveErrorFallback"),
            }),
        }
      );
      return;
    }
    createVapp.mutate(
      { name, description, shutdown_action: shutdownAction, members: draftMembers },
      {
        onSuccess: (created) => {
          setSelectedId(created.id);
          setEditorOpen(false);
          toast({ title: t("computeCatalog.vapps.createdTitle", { name: created.name }) });
        },
        onError: (err) =>
          toast({
            variant: "destructive",
            title: t("computeCatalog.vapps.createErrorTitle"),
            description: err instanceof Error ? err.message : t("computeCatalog.vapps.createErrorFallback"),
          }),
      }
    );
  };

  const triggerOrchestration = (direction: "start" | "stop" | "snapshot") => {
    if (!activeVapp) return;
    setLastExecution(null);
    runVappAction.mutate(
      { vappId: activeVapp.id, direction, snapshotNamePrefix: activeVapp.name.slice(0, 32) },
      {
        onSuccess: (result) => {
          setLastExecution(result);
          toast({
            title: t("computeCatalog.vapps.actionQueuedTitle", {
              direction: directionLabel(direction),
              count: result.queued.length,
            }),
            description:
              result.skipped.length > 0
                ? t("computeCatalog.vapps.skippedSummary", { count: result.skipped.length })
                : undefined,
          });
        },
        onError: (err) =>
          toast({
            variant: "destructive",
            title: t("computeCatalog.vapps.actionRefusedTitle", { direction: directionLabel(direction) }),
            description: err instanceof Error ? err.message : t("computeCatalog.vapps.actionRefusedFallback"),
          }),
      }
    );
  };

  const groupedTiers = React.useMemo(() => {
    if (!activeVapp) return [];
    const tiers = new Map<number, NonNullable<VappView["members"]>>();
    for (const member of activeVapp.members ?? []) {
      const list = tiers.get(member.boot_order) ?? [];
      list.push(member);
      tiers.set(member.boot_order, list);
    }
    return Array.from(tiers.entries()).sort((a, b) => a[0] - b[0]);
  }, [activeVapp]);

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.compute")}
        title={t("nav.sections.vapps")}
        description={t("sections.descriptions.vapps")}
        actions={
          canOperate ? (
            <Button onClick={openCreate} className="gap-1.5">
              <Plus className="size-4" aria-hidden="true" />
              {t("computeCatalog.vapps.newVapp")}
            </Button>
          ) : null
        }
      />

      <div className="grid gap-6 lg:grid-cols-5">
        <Card className="lg:col-span-2">
          <CardHeader className="border-b pb-4">
            <CardTitle>{t("computeCatalog.vapps.listTitle", { count: vapps.length })}</CardTitle>
            <CardDescription>{t("computeCatalog.vapps.listDesc")}</CardDescription>
          </CardHeader>
          <CardContent className="space-y-3 pt-4">
            {vappsQuery.isError && <QueryErrorState query={vappsQuery} />}
            {vappsQuery.isError && vappsQuery.data === undefined ? null : vappsQuery.isLoading ? (
              <div className="flex items-center gap-2 py-8 text-sm text-muted-foreground">
                <Loader2 className="size-4 animate-spin" aria-hidden="true" />
                {t("computeCatalog.vapps.loading")}
              </div>
            ) : vapps.length === 0 ? (
              <EmptyState
                icon={Workflow}
                title={t("computeCatalog.vapps.emptyTitle")}
                description={t("computeCatalog.vapps.emptyDesc")}
                action={
                  canOperate ? (
                    <Button size="sm" onClick={openCreate}>
                      <Plus className="size-4" aria-hidden="true" />
                      {t("computeCatalog.vapps.createVapp")}
                    </Button>
                  ) : null
                }
              />
            ) : (
              vapps.map((vapp) => {
                const isSelected = activeVapp?.id === vapp.id;
                const memberCount = (vapp.members ?? []).length;
                return (
                  <button
                    key={vapp.id}
                    type="button"
                    onClick={() => {
                      setSelectedId(vapp.id);
                      setLastExecution(null);
                    }}
                    className={`w-full cursor-pointer rounded-xl border p-3.5 text-left transition-colors ${
                      isSelected ? "border-primary bg-primary/5" : "bg-muted/20 hover:bg-muted/40"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-medium text-foreground">{vapp.name}</span>
                      <Badge variant="outline" className="text-[11px]">
                        {memberCount === 1
                          ? t("computeCatalog.vapps.vmCountOne", { count: memberCount })
                          : t("computeCatalog.vapps.vmCountMany", { count: memberCount })}
                      </Badge>
                    </div>
                    {vapp.description ? (
                      <p className="mt-1 line-clamp-2 text-xs text-muted-foreground">{vapp.description}</p>
                    ) : null}
                    <div className="mt-2 flex items-center gap-2 text-[11px] text-muted-foreground">
                      <span>
                        {t("computeCatalog.vapps.shutdownLabel", {
                          action: shutdownActionLabel(vapp.shutdown_action),
                        })}
                      </span>
                    </div>
                  </button>
                );
              })
            )}
          </CardContent>
        </Card>

        <Card className="lg:col-span-3">
          {!activeVapp ? (
            <CardContent className="py-12 text-center text-sm text-muted-foreground">
              {t("computeCatalog.vapps.selectPrompt")}
            </CardContent>
          ) : (
            <>
              <CardHeader className="flex flex-col gap-3 border-b pb-4 sm:flex-row sm:items-start sm:justify-between">
                <div>
                  <CardTitle>{activeVapp.name}</CardTitle>
                  <CardDescription>{activeVapp.description || t("computeCatalog.vapps.defaultDesc")}</CardDescription>
                </div>
                {canOperate ? (
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Button size="sm" variant="outline" onClick={() => openEdit(activeVapp)} className="gap-1">
                      <Pencil className="size-3.5" aria-hidden="true" />
                      {t("computeCatalog.vapps.editTiers")}
                    </Button>
                    <Button
                      size="sm"
                      disabled={runVappAction.isPending || (activeVapp.members ?? []).length === 0}
                      onClick={() => triggerOrchestration("start")}
                      className="gap-1"
                    >
                      <Play className="size-3.5" aria-hidden="true" />
                      {t("computeCatalog.vapps.startVapp")}
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={runVappAction.isPending || (activeVapp.members ?? []).length === 0}
                      onClick={() => triggerOrchestration("stop")}
                      className="gap-1"
                    >
                      <Square className="size-3.5" aria-hidden="true" />
                      {t("computeCatalog.vapps.stopVapp")}
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={runVappAction.isPending || (activeVapp.members ?? []).length === 0}
                      onClick={() => triggerOrchestration("snapshot")}
                      className="gap-1"
                    >
                      <Camera className="size-3.5" aria-hidden="true" />
                      {t("computeCatalog.vapps.snapshot")}
                    </Button>
                    <Button
                      size="icon"
                      variant="ghost"
                      className="size-8 text-muted-foreground hover:text-destructive"
                      aria-label={t("computeCatalog.vapps.deleteAria", { name: activeVapp.name })}
                      onClick={() =>
                        deleteVapp.mutate(activeVapp.id, {
                          onSuccess: () => toast({ title: t("computeCatalog.vapps.deletedTitle") }),
                          onError: (err) =>
                            toast({
                              variant: "destructive",
                              title: t("computeCatalog.vapps.deleteErrorTitle"),
                              description:
                                err instanceof Error ? err.message : t("computeCatalog.vapps.deleteErrorFallback"),
                            }),
                        })
                      }
                    >
                      <Trash2 className="size-3.5" aria-hidden="true" />
                    </Button>
                  </div>
                ) : null}
              </CardHeader>

              <CardContent className="space-y-5 pt-4">
                {lastExecution && lastExecution.vapp_id === activeVapp.id ? (
                  <Alert>
                    <AlertTitle>
                      {t("computeCatalog.vapps.orchestratedSummary", {
                        direction: directionLabel(lastExecution.direction),
                        queued: lastExecution.queued.length,
                        skipped: lastExecution.skipped.length,
                      })}
                    </AlertTitle>
                    {lastExecution.skipped.length > 0 ? (
                      <AlertDescription className="mt-1 space-y-0.5 text-xs">
                        {lastExecution.skipped.map((item) => (
                          <div key={item.vm_id}>
                            <span className="font-medium">{item.vm_name}:</span> {item.reason}
                          </div>
                        ))}
                      </AlertDescription>
                    ) : null}
                  </Alert>
                ) : null}

                <div className="space-y-3">
                  <p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                    {t("computeCatalog.vapps.startupTiersHeading")}
                  </p>
                  {groupedTiers.length === 0 ? (
                    <p className="rounded-lg border border-dashed p-4 text-center text-xs text-muted-foreground">
                      {t("computeCatalog.vapps.noMembersHint")}
                    </p>
                  ) : (
                    groupedTiers.map(([order, members]) => (
                      <div key={order} className="rounded-xl border bg-muted/20 p-3.5">
                        <div className="mb-2 flex items-center justify-between text-xs">
                          <span className="font-semibold text-foreground">
                            {t("computeCatalog.vapps.tierLabel", { order })}
                          </span>
                          <span className="flex items-center gap-2 text-muted-foreground">
                            <Clock className="size-3" aria-hidden="true" />
                            {t("computeCatalog.vapps.tierDelays", {
                              start: members[0]?.start_delay_seconds ?? 0,
                              stop: members[0]?.stop_delay_seconds ?? 0,
                            })}
                          </span>
                        </div>
                        <div className="grid gap-2 sm:grid-cols-2">
                          {members.map((member) => (
                            <div
                              key={member.id}
                              className="flex items-center justify-between gap-2 rounded-lg border bg-card px-3 py-2 text-xs"
                            >
                              <div className="min-w-0">
                                <p className="truncate font-medium text-foreground">{member.vm_display_name}</p>
                                <p className="text-[11px] text-muted-foreground">
                                  {member.startup_action === "none"
                                    ? t("computeCatalog.vapps.excludedFromPower")
                                    : t("computeCatalog.vapps.powerOn")}
                                  {member.wait_for_guest ? t("computeCatalog.vapps.waitGuestSuffix") : ""}
                                </p>
                              </div>
                              <StatusBadge status={member.observed_state} />
                            </div>
                          ))}
                        </div>
                      </div>
                    ))
                  )}
                </div>

                <Tabs value={planDirection} onValueChange={(v) => setPlanDirection(v as "start" | "stop" | "snapshot")}>
                  <div className="flex items-center justify-between gap-2">
                    <p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                      {t("computeCatalog.vapps.timelineHeading")}
                    </p>
                    <TabsList>
                      <TabsTrigger value="start" className="gap-1 text-xs">
                        <ArrowUp className="size-3" aria-hidden="true" />
                        {t("computeCatalog.vapps.planStart")}
                      </TabsTrigger>
                      <TabsTrigger value="stop" className="gap-1 text-xs">
                        <ArrowDown className="size-3" aria-hidden="true" />
                        {t("computeCatalog.vapps.planStop")}
                      </TabsTrigger>
                      <TabsTrigger value="snapshot" className="text-xs">
                        {t("computeCatalog.vapps.planSnapshot")}
                      </TabsTrigger>
                    </TabsList>
                  </div>
                  <TabsContent value={planDirection} className="mt-3">
                    {(planQuery.data ?? []).length === 0 ? (
                      <p className="text-xs text-muted-foreground">{t("computeCatalog.vapps.noPlanSteps")}</p>
                    ) : (
                      <div className="space-y-1.5">
                        {(planQuery.data ?? []).map((step) => (
                          <div
                            key={`${step.tier_index}-${step.vm_id}`}
                            className="flex items-center justify-between rounded-lg border px-3 py-1.5 text-xs"
                          >
                            <div className="flex items-center gap-2">
                              <Badge variant="secondary" className="text-[10px]">
                                {t("computeCatalog.vapps.waveLabel", {
                                  wave: step.tier_index,
                                  tier: step.boot_order,
                                })}
                              </Badge>
                              <span className="font-medium">{step.vm_name}</span>
                              <span className="font-mono text-[11px] text-muted-foreground">{step.operation}</span>
                            </div>
                            <span className="font-mono text-muted-foreground">
                              {t("computeCatalog.vapps.cumulativeDelay", { seconds: step.cumulative_delay_seconds })}
                            </span>
                          </div>
                        ))}
                      </div>
                    )}
                  </TabsContent>
                </Tabs>
              </CardContent>
            </>
          )}
        </Card>
      </div>

      <Dialog open={editorOpen} onOpenChange={setEditorOpen}>
        <DialogContent className="sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle>
              {editingVapp
                ? t("computeCatalog.vapps.editTitle", { name: editingVapp.name })
                : t("computeCatalog.vapps.createTitle")}
            </DialogTitle>
            <DialogDescription>{t("computeCatalog.vapps.editorDesc")}</DialogDescription>
          </DialogHeader>
          <div className="max-h-[65vh] space-y-4 overflow-y-auto pr-1">
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label={t("computeCatalog.vapps.nameLabel")} required>
                <Input
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder={t("computeCatalog.vapps.namePlaceholder")}
                />
              </Field>
              <Field label={t("computeCatalog.vapps.shutdownActionLabel")}>
                <Select value={shutdownAction} onValueChange={(v) => setShutdownAction(v as "shutdown" | "poweroff")}>
                  <SelectTrigger className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="shutdown">{t("computeCatalog.vapps.shutdownGraceful")}</SelectItem>
                    <SelectItem value="poweroff">{t("computeCatalog.vapps.shutdownForce")}</SelectItem>
                  </SelectContent>
                </Select>
              </Field>
            </div>
            <Field label={t("common.description")}>
              <Input
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                placeholder={t("computeCatalog.vapps.descPlaceholder")}
              />
            </Field>

            <div className="space-y-2">
              <p className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
                {t("computeCatalog.vapps.memberVmsHeading")}
              </p>
              {vms.length === 0 ? (
                <p className="text-xs text-muted-foreground">{t("computeCatalog.vapps.noProjectVms")}</p>
              ) : (
                <div className="space-y-2">
                  {vms.map((vm) => {
                    const entry = draftMembers.find((m) => m.vm_id === vm.id);
                    return (
                      <div key={vm.id} className="space-y-2 rounded-lg border p-3">
                        <label className="flex cursor-pointer items-center justify-between gap-2 text-sm">
                          <span className="flex items-center gap-2 font-medium">
                            <Checkbox
                              checked={Boolean(entry)}
                              onCheckedChange={(checked) => toggleVmInDraft(vm.id, checked === true)}
                            />
                            {vm.display_name}
                          </span>
                          <StatusBadge status={vm.observed_state ?? "unknown"} />
                        </label>
                        {entry ? (
                          <div className="grid gap-2 pt-1 sm:grid-cols-4">
                            <Field label={t("computeCatalog.vapps.bootTierLabel")}>
                              <Input
                                type="number"
                                min={1}
                                max={100}
                                value={entry.boot_order}
                                onChange={(e) => patchMember(vm.id, { boot_order: Math.max(1, Number(e.target.value) || 1) })}
                              />
                            </Field>
                            <Field label={t("computeCatalog.vapps.startDelayLabel")}>
                              <Input
                                type="number"
                                min={0}
                                max={3600}
                                value={entry.start_delay_seconds}
                                onChange={(e) =>
                                  patchMember(vm.id, { start_delay_seconds: Math.max(0, Number(e.target.value) || 0) })
                                }
                              />
                            </Field>
                            <Field label={t("computeCatalog.vapps.stopDelayLabel")}>
                              <Input
                                type="number"
                                min={0}
                                max={3600}
                                value={entry.stop_delay_seconds}
                                onChange={(e) =>
                                  patchMember(vm.id, { stop_delay_seconds: Math.max(0, Number(e.target.value) || 0) })
                                }
                              />
                            </Field>
                            <Field label={t("computeCatalog.vapps.actionLabel")}>
                              <Select
                                value={entry.startup_action}
                                onValueChange={(v) => patchMember(vm.id, { startup_action: v as "power_on" | "none" })}
                              >
                                <SelectTrigger className="w-full">
                                  <SelectValue />
                                </SelectTrigger>
                                <SelectContent>
                                  <SelectItem value="power_on">{t("computeCatalog.vapps.powerOn")}</SelectItem>
                                  <SelectItem value="none">{t("computeCatalog.vapps.manualOnly")}</SelectItem>
                                </SelectContent>
                              </Select>
                            </Field>
                          </div>
                        ) : null}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setEditorOpen(false)}>
              {t("common.cancel")}
            </Button>
            <Button disabled={!name.trim() || createVapp.isPending || updateVapp.isPending} onClick={handleSave}>
              {editingVapp ? t("computeCatalog.vapps.saveVapp") : t("computeCatalog.vapps.createVapp")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
