"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import { ArrowRightLeft, Disc3, Download, Gauge, Package, Scissors, Trash2 } from "lucide-react";
import type { ManagedVm } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

import { useToast } from "@/hooks/use-toast";
import { useDisks } from "@/queries/compute";
import { usePlacementCapacity } from "@/queries/provisioning";
import { usePools } from "@/queries/storage";
import { useLiveMoveDisk, useReclaimDiskSpace, useUpdateDiskQos } from "@/queries/storage-clusters";
import {
  useDeleteOvaExport,
  useExportOva,
  useMoveDisk,
  useOvaExports,
  useStoragePolicies,
} from "@/queries/storage-ops";
import { BrowserIsoControl } from "./browser-iso";
import { VmIsoPicker } from "./vm-iso-picker";
import { Field } from "./form-bits";
import { useI18n } from "./i18n-provider";
import { StatusBadge } from "./status-badge";

export function VmStorageTab({ projectId, vm, admin }: { projectId: string; vm: ManagedVm; admin: boolean }) {
  const { t, formatBytes } = useI18n();
  const { toast } = useToast();
  const disksQuery = useDisks(projectId);
  const poolsQuery = usePools();
  const capacityQuery = usePlacementCapacity(projectId);
  const policiesQuery = useStoragePolicies();
  const moveDisk = useMoveDisk(projectId, vm);
  const liveMoveDisk = useLiveMoveDisk(projectId, vm);
  const updateQos = useUpdateDiskQos(projectId, vm.id);
  const reclaimSpace = useReclaimDiskSpace(projectId, vm.id);
  const exportsQuery = useOvaExports(projectId, vm.id);
  const exportOva = useExportOva(projectId, vm);
  const deleteExport = useDeleteOvaExport(projectId, vm.id);

  const [selectedDiskId, setSelectedDiskId] = React.useState("");
  const [targetPoolId, setTargetPoolId] = React.useState("");
  const [exportName, setExportName] = React.useState("");

  const [qosDiskId, setQosDiskId] = React.useState("");
  const [policyIdOverride, setPolicyIdOverride] = React.useState<string | null>(null);
  const [readIopsDraft, setReadIopsDraft] = React.useState<string | null>(null);
  const [writeIopsDraft, setWriteIopsDraft] = React.useState<string | null>(null);
  const [mountPoint, setMountPoint] = React.useState("");

  const movableDisks = (disksQuery.data ?? []).filter(
    (disk) => disk.vm_id === vm.id && (disk.role === "root" || disk.role === "data") && disk.state === "READY"
  );
  const sameNodePools = (poolsQuery.data ?? []).filter((pool) => pool.node_id === vm.node_id);
  const activeDisk = movableDisks.find((d) => d.id === selectedDiskId) ?? movableDisks[0];
  const qosDisk = movableDisks.find((d) => d.id === qosDiskId) ?? movableDisks[0];
  const targetPoolChoices = sameNodePools.filter((p) => !activeDisk || p.id !== activeDisk.pool_id);
  const isRunning = vm.observed_state === "running" || vm.observed_state === "paused";
  const policies = policiesQuery.data ?? [];
  const capPoolsById = new Map((capacityQuery.data?.pools ?? []).map((p) => [p.id, p]));
  const activePolicyId = activeDisk?.storage_policy_id ?? vm.storage_policy_id;
  const activePolicy = activePolicyId ? policies.find((p) => p.id === activePolicyId) : undefined;
  const movePoolError = (poolId: string): string | null => {
    const cap = capPoolsById.get(poolId);
    const pool = targetPoolChoices.find((p) => p.id === poolId);
    if (!pool) return null;
    if (cap && (!cap.running || !cap.supported)) {
      return t("vmOps.storage.poolInactive", { pool: pool.name });
    }
    const freeBytes = cap ? cap.free_bytes : pool.available_bytes;
    if (activeDisk && freeBytes < activeDisk.capacity_bytes) {
      return t("vmOps.storage.insufficientSpace", {
        pool: pool.name,
        free: formatBytes(freeBytes),
        needed: formatBytes(activeDisk.capacity_bytes),
      });
    }
    if (activePolicy && !activePolicy.pool_types.includes(pool.type)) {
      return t("vmOps.storage.policyMismatch", {
        pool: pool.name,
        poolType: pool.type,
        allowed: activePolicy.pool_types.join(", "),
      });
    }
    return null;
  };
  const selectedMoveError = targetPoolId ? movePoolError(targetPoolId) : null;

  const policyId = policyIdOverride ?? qosDisk?.storage_policy_id ?? "none";
  const readIops = readIopsDraft ?? (qosDisk?.read_iops_sec != null ? String(qosDisk.read_iops_sec) : "");
  const writeIops = writeIopsDraft ?? (qosDisk?.write_iops_sec != null ? String(qosDisk.write_iops_sec) : "");

  return (
    <div className="space-y-6">
      <div className="space-y-3 rounded-xl border bg-card p-5">
        <div className="flex items-center gap-2">
          <Disc3 className="size-4 text-muted-foreground" aria-hidden="true" />
          <span className="text-sm font-medium">{t("vmOps.storage.cdromTitle")}</span>
          {isRunning && <Badge variant="outline">{t("vmOps.storage.liveIsoChange")}</Badge>}
        </div>
        <VmIsoPicker projectId={projectId} vm={vm} />
        <BrowserIsoControl projectId={projectId} vm={vm} admin={admin} />
      </div>

      <div className="space-y-3 rounded-xl border bg-card p-5">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <ArrowRightLeft className="size-4 text-muted-foreground" aria-hidden="true" />
            <span className="text-sm font-medium">{t("vmOps.storage.storageVmotionTitle")}</span>
          </div>
          <Badge variant={isRunning ? "default" : "outline"}>
            {isRunning ? t("vmOps.storage.liveBlockcopy") : t("vmOps.storage.offlineCopy")}
          </Badge>
        </div>
        {movableDisks.length === 0 || targetPoolChoices.length === 0 ? (
          <p className="text-xs text-muted-foreground">
            {t("vmOps.storage.movePrereq", { node: vm.node_name })}
          </p>
        ) : (
          <div className="grid gap-3 sm:grid-cols-3">
            <ResourceSelect
              value={activeDisk?.id ?? ""}
              onValueChange={setSelectedDiskId}
              placeholder={t("vmOps.storage.chooseDisk")}
              options={movableDisks.map((disk) => ({
                value: disk.id,
                label: `${disk.volume_name} (${formatBytes(disk.capacity_bytes)})`,
                filters: {
                  [t("common.status")]: disk.state,
                  [t("opsSecurity.accessAcls.colRole")]: disk.role,
                  [t("opsSecurity.monitoring.kindVm")]: disk.vm_name,
                },
              }))}
            />
            <ResourceSelect
              value={targetPoolId}
              onValueChange={setTargetPoolId}
              placeholder={t("vmOps.storage.destinationPool")}
              options={targetPoolChoices.map((pool) => {
                const cap = capPoolsById.get(pool.id);
                const free = cap ? cap.free_bytes : pool.available_bytes;
                const err = movePoolError(pool.id);
                return ({
                  value: pool.id,
                  label: t("vmOps.storage.poolFreeOption", {
                    name: pool.name,
                    type: pool.type,
                    free: formatBytes(free),
                  }),
                  disabled: Boolean(err),
                  filters: { [t("storageNetwork.dc.colType")]: pool.type, [t("workloads.colNode")]: pool.node_name },
                });
              })}
            />
            <Button
              type="button"
              size="sm"
              disabled={!activeDisk || !targetPoolId || Boolean(selectedMoveError) || moveDisk.isPending || liveMoveDisk.isPending}
              onClick={() => {
                if (!activeDisk || !targetPoolId) return;
                const runner = isRunning ? liveMoveDisk : moveDisk;
                runner.mutate(
                  { diskId: activeDisk.id, targetPoolId },
                  {
                    onSuccess: () => {
                      toast({
                        title: isRunning ? t("vmOps.storage.liveMoveQueued") : t("vmOps.storage.offlineMoveQueued"),
                        description: activeDisk.volume_name,
                      });
                      setTargetPoolId("");
                    },
                    onError: (err) =>
                      toast({
                        variant: "destructive",
                        title: t("vmOps.storage.moveRefused"),
                        description: err instanceof Error ? err.message : t("vmOps.storage.moveFailedFallback"),
                      }),
                  }
                );
              }}
            >
              {isRunning ? t("vmOps.storage.liveMigrateDisk") : t("vmOps.storage.moveDisk")}
            </Button>
          </div>
        )}
        {selectedMoveError ? <p className="text-xs font-medium text-destructive">{selectedMoveError}</p> : null}
      </div>

      <div className="space-y-4 rounded-xl border bg-card p-5">
        <div className="flex items-center gap-2">
          <Gauge className="size-4 text-muted-foreground" aria-hidden="true" />
          <span className="text-sm font-medium">{t("vmOps.storage.qosTitle")}</span>
        </div>
        {movableDisks.length === 0 ? (
          <p className="text-xs text-muted-foreground">{t("vmOps.storage.noReadyDisks")}</p>
        ) : (
          <div className="space-y-4">
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
              <Field label={t("vmOps.storage.targetDisk")}>
                <ResourceSelect
                  value={qosDisk?.id ?? ""}
                  onValueChange={(next) => {
                    setQosDiskId(next);
                    setPolicyIdOverride(null);
                    setReadIopsDraft(null);
                    setWriteIopsDraft(null);
                  }}
                  placeholder={t("vmOps.storage.chooseDisk")}
                  title={t("vmOps.storage.targetDisk")}
                  options={movableDisks.map((disk) => ({
                    value: disk.id,
                    label: disk.volume_name,
                    filters: {
                      [t("common.status")]: disk.state,
                      [t("opsSecurity.accessAcls.colRole")]: disk.role,
                      [t("opsSecurity.monitoring.kindVm")]: disk.vm_name,
                    },
                  }))}
                />
              </Field>
              <Field label={t("vmOps.storage.storagePolicy")}>
                <ResourceSelect
                  value={policyId}
                  onValueChange={setPolicyIdOverride}
                  placeholder={t("vmOps.storage.policyBindingPlaceholder")}
                  title={t("vmOps.storage.storagePolicy")}
                  options={[
                    { value: "none", label: t("vmOps.storage.noDirectPolicy") },
                    ...policies.map((pol) => ({ value: pol.id, label: pol.name })),
                  ]}
                />
              </Field>
              <Field label={t("vmOps.storage.readIopsLimit")} htmlFor="disk-read-iops">
                <Input
                  id="disk-read-iops"
                  type="number"
                  min={0}
                  placeholder={t("vmOps.storage.unlimitedPlaceholder")}
                  value={readIops}
                  onChange={(e) => setReadIopsDraft(e.target.value)}
                />
              </Field>
              <Field label={t("vmOps.storage.writeIopsLimit")} htmlFor="disk-write-iops">
                <Input
                  id="disk-write-iops"
                  type="number"
                  min={0}
                  placeholder={t("vmOps.storage.unlimitedPlaceholder")}
                  value={writeIops}
                  onChange={(e) => setWriteIopsDraft(e.target.value)}
                />
              </Field>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2">
                <Input
                  className="h-8 w-52 text-xs"
                  placeholder={t("vmOps.storage.mountpointPlaceholder")}
                  value={mountPoint}
                  onChange={(e) => setMountPoint(e.target.value)}
                />
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={!qosDisk || !isRunning || reclaimSpace.isPending}
                  onClick={() => {
                    if (!qosDisk) return;
                    reclaimSpace.mutate(
                      { diskId: qosDisk.id, mount_point: mountPoint.trim() || null },
                      {
                        onSuccess: (res) => toast({ title: t("vmOps.storage.trimComplete"), description: res.detail }),
                        onError: (err) =>
                          toast({
                            variant: "destructive",
                            title: t("vmOps.storage.trimFailed"),
                            description: err instanceof Error ? err.message : t("vmOps.storage.trimFailedFallback"),
                          }),
                      }
                    );
                  }}
                  className="gap-1.5"
                >
                  <Scissors className="size-3.5" aria-hidden="true" />
                  {t("vmOps.storage.reclaimSpaceButton")}
                </Button>
              </div>
              <Button
                type="button"
                size="sm"
                disabled={!qosDisk || updateQos.isPending}
                onClick={() => {
                  if (!qosDisk) return;
                  updateQos.mutate(
                    {
                      diskId: qosDisk.id,
                      storage_policy_id: policyId === "none" ? null : policyId,
                      read_iops_sec: readIops.trim() ? Number(readIops) : 0,
                      write_iops_sec: writeIops.trim() ? Number(writeIops) : 0,
                    },
                    {
                      onSuccess: () => {
                        setPolicyIdOverride(null);
                        setReadIopsDraft(null);
                        setWriteIopsDraft(null);
                        toast({ title: t("vmOps.storage.qosUpdated"), description: qosDisk.volume_name });
                      },
                      onError: (err) =>
                        toast({
                          variant: "destructive",
                          title: t("vmOps.storage.qosRefused"),
                          description: err instanceof Error ? err.message : t("vmOps.storage.qosFailedFallback"),
                        }),
                    }
                  );
                }}
              >
                {t("vmOps.storage.applyQosButton")}
              </Button>
            </div>
          </div>
        )}
      </div>

      <div className="space-y-4 rounded-xl border bg-card p-5">
        <div className="flex items-center gap-2">
          <Package className="size-4 text-muted-foreground" aria-hidden="true" />
          <span className="text-sm font-medium">{t("vmOps.storage.ovaExportsTitle")}</span>
        </div>

        {(exportsQuery.data ?? []).length > 0 ? (
          <div className="divide-y rounded-lg border">
            {(exportsQuery.data ?? []).map((exp) => (
              <div key={exp.id} className="flex items-center justify-between gap-2 px-3 py-2 text-xs">
                <div className="min-w-0">
                  <div className="flex items-center gap-2">
                    <span className="font-medium">{exp.filename}</span>
                    <StatusBadge status={exp.state} />
                  </div>
                  <p className="text-muted-foreground">
                    {exp.size_bytes != null ? formatBytes(exp.size_bytes) : t("vmOps.storage.exportPending")}
                  </p>
                </div>
                <div className="flex items-center gap-1">
                  {exp.state === "READY" ? (
                    <Button size="sm" variant="outline" asChild>
                      <a href={`/api/v1/projects/${projectId}/vms/${vm.id}/ova-exports/${exp.id}/download`}>
                        <Download className="size-3.5" aria-hidden="true" />
                      </a>
                    </Button>
                  ) : null}
                  <Button size="sm" variant="ghost" onClick={() => deleteExport.mutate(exp.id)}>
                    <Trash2 className="size-3.5 text-destructive" aria-hidden="true" />
                  </Button>
                </div>
              </div>
            ))}
          </div>
        ) : (
          <p className="text-xs text-muted-foreground">{t("vmOps.storage.noOvaExports")}</p>
        )}

        <form
          className="flex flex-col gap-2 sm:flex-row sm:items-end"
          onSubmit={(e) => {
            e.preventDefault();
            if (!exportName.trim()) return;
            exportOva.mutate(exportName.trim(), {
              onSuccess: () => {
                toast({ title: t("vmOps.storage.ovaExportQueued"), description: `${exportName.trim()}.ova` });
                setExportName("");
              },
              onError: (err) =>
                toast({
                  variant: "destructive",
                  title: t("vmOps.storage.ovaExportRefused"),
                  description: err instanceof Error ? err.message : t("vmOps.storage.ovaExportFailedFallback"),
                }),
            });
          }}
        >
          <div className="flex-1">
            <Field label={t("vmOps.storage.archiveNameLabel")} htmlFor="ova-export-name" required>
              <Input
                id="ova-export-name"
                value={exportName}
                placeholder={`${vm.name}-appliance`}
                onChange={(e) => setExportName(e.target.value)}
              />
            </Field>
          </div>
          <Button type="submit" size="sm" disabled={!exportName.trim() || exportOva.isPending}>
            {t("vmOps.storage.exportOvaButton")}
          </Button>
        </form>
      </div>
    </div>
  );
}
