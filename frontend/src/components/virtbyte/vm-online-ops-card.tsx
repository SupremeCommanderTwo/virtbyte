"use client";

import * as React from "react";
import { AlertTriangle, Copy, Cpu, HardDrive, Loader2 } from "lucide-react";
import type { DiskView, HardwareProfile, ManagedVm } from "@/api/types";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { useToast } from "@/hooks/use-toast";
import { hardwareSizingError, normalizeHardware } from "@/lib/hardware";
import { evaluateResizeRefusal, relevantUserQuotas } from "@/lib/placement";
import { useDisks } from "@/queries/compute";
import { useCloneVm, useHotPlugCpuMem, useHotPlugDiskAttach, useResizeVmDisk } from "@/queries/enterprise";
import { useUsage } from "@/queries/projects";
import { usePlacementCapacity } from "@/queries/provisioning";
import { useMyQuotas } from "@/queries/user-quotas";
import { Field, UnitInput } from "./form-bits";
import { useI18n } from "./i18n-provider";

const GIB = 1024 ** 3;
const MAX_DATA_DISKS = 16;

export function VmOnlineOpsCard({ projectId, vm }: { projectId: string; vm: ManagedVm }) {
  const { t, locale, formatBytes } = useI18n();
  const { toast } = useToast();
  const [vcpus, setVcpus] = React.useState(String(vm.vcpus));
  const [memoryMib, setMemoryMib] = React.useState(String(Math.round(vm.memory_bytes / (1024 ** 2))));
  const [attachGib, setAttachGib] = React.useState("4");
  const [growGib, setGrowGib] = React.useState("");
  const [cloneName, setCloneName] = React.useState(`${vm.name}-clone`);
  const [linkedClone, setLinkedClone] = React.useState(true);

  const disksQuery = useDisks(projectId);
  const capacityQuery = usePlacementCapacity(projectId);
  const usageQuery = useUsage(projectId);
  const myQuotasQuery = useMyQuotas();

  const vmDisks = (disksQuery.data ?? []).filter((d: DiskView) => d.vm_id === vm.id);
  const rootDisk = vmDisks.find((d: DiskView) => d.role === "root");
  const dataDiskCount = vmDisks.filter((d: DiskView) => d.role === "data").length;
  const effectiveGrowGib = growGib || String(rootDisk ? Math.max(2, Math.ceil(rootDisk.capacity_bytes / GIB) + 1) : 20);

  const hostNode = capacityQuery.data?.nodes.find((n) => n.id === vm.node_id);
  const rootPool = capacityQuery.data?.pools.find((p) => p.id === rootDisk?.pool_id);

  const hotPlugCm = useHotPlugCpuMem(projectId);
  const attachDisk = useHotPlugDiskAttach(projectId);
  const resizeDisk = useResizeVmDisk(projectId);
  const cloneVm = useCloneVm(projectId);

  const busy = hotPlugCm.isPending || attachDisk.isPending || resizeDisk.isPending || cloneVm.isPending;

  const targetVcpus = Number(vcpus);
  const targetMemMib = Number(memoryMib);
  const hw = normalizeHardware(vm.hardware as Partial<HardwareProfile>);
  const hwError =
    Number.isFinite(targetVcpus) && Number.isFinite(targetMemMib)
      ? hardwareSizingError(targetVcpus, targetMemMib, hw, locale)
      : null;
  const hotPlugError =
    evaluateResizeRefusal({
      capacity: capacityQuery.data,
      vm,
      targetVcpus,
      targetMemoryMib: targetMemMib,
      projectUsage: usageQuery.data,
      myQuotas: myQuotasQuery.data,
      projectId,
      locale,
    }) ?? hwError;

  const attachGibNum = Number(attachGib);
  const userQuotas = relevantUserQuotas(myQuotasQuery.data, projectId);
  const attachDiskError = (() => {
    if (!Number.isFinite(attachGibNum) || attachGibNum < 1) return t("vmOps.online.diskSizeMinError");
    if (dataDiskCount >= MAX_DATA_DISKS) return t("vmOps.online.maxDataDisksError", { max: MAX_DATA_DISKS });
    const needBytes = attachGibNum * GIB;
    if (rootPool && rootPool.free_bytes < needBytes) {
      return t("vmOps.online.poolInsufficientFree", {
        pool: rootPool.name,
        free: formatBytes(rootPool.free_bytes),
      });
    }
    if (userQuotas.some((q) => q.max_disk_bytes != null && q.used.disk_bytes + needBytes > q.max_disk_bytes)) {
      return t("vmOps.online.userDiskQuotaExceeded");
    }
    return null;
  })();

  const growGibNum = Number(effectiveGrowGib);
  const growDiskError = (() => {
    if (!rootDisk) return null;
    if (!Number.isFinite(growGibNum) || growGibNum * GIB <= rootDisk.capacity_bytes) {
      return t("vmOps.online.growTargetTooSmall", { size: formatBytes(rootDisk.capacity_bytes) });
    }
    const delta = growGibNum * GIB - rootDisk.capacity_bytes;
    if (rootPool && rootPool.available_bytes < delta) {
      return t("vmOps.online.growPoolInsufficient", {
        free: formatBytes(rootPool.available_bytes),
        needed: formatBytes(delta),
      });
    }
    if (userQuotas.some((q) => q.max_disk_bytes != null && q.used.disk_bytes + delta > q.max_disk_bytes)) {
      return t("vmOps.online.growUserQuotaExceeded");
    }
    return null;
  })();

  const cloneError = (() => {
    if (!usageQuery.data && userQuotas.length === 0) return null;
    if (
      usageQuery.data &&
      (usageQuery.data.used_vms + 1 > usageQuery.data.max_vms ||
        usageQuery.data.used_vcpus + vm.vcpus > usageQuery.data.max_vcpus ||
        usageQuery.data.used_memory_bytes + vm.memory_bytes > usageQuery.data.max_memory_bytes)
    ) {
      return t("vmOps.online.cloneProjectQuotaExceeded");
    }
    const rootCap = rootDisk?.capacity_bytes ?? 0;
    if (
      userQuotas.some(
        (q) =>
          (q.max_vms != null && q.used.vms + 1 > q.max_vms) ||
          (q.max_vcpus != null && q.used.vcpus + vm.vcpus > q.max_vcpus) ||
          (q.max_memory_bytes != null && q.used.memory_bytes + vm.memory_bytes > q.max_memory_bytes) ||
          (q.max_disk_bytes != null && q.used.disk_bytes + rootCap > q.max_disk_bytes)
      )
    ) {
      return t("vmOps.online.cloneUserQuotaExceeded");
    }
    return null;
  })();

  return (
    <Card>
      <CardHeader className="border-b pb-4">
        <CardTitle className="flex items-center gap-2 text-base">
          <Cpu className="size-4 text-primary" aria-hidden="true" />
          {t("vmOps.online.title")}
        </CardTitle>
        <CardDescription>{t("vmOps.online.subtitle")}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-5 pt-5">
        {hostNode ? (
          <div className="flex flex-wrap items-center gap-2 rounded-lg border bg-muted/30 px-3 py-2 text-xs text-muted-foreground">
            <span>{t("vmOps.online.hostHeadroom", { host: hostNode.name })}</span>
            <Badge variant="secondary">{t("vmOps.online.maxVcpu", { count: hostNode.available_vcpus + vm.vcpus })}</Badge>
            <Badge variant="secondary">
              {t("vmOps.online.maxRam", { amount: formatBytes(hostNode.available_memory_bytes + vm.memory_bytes) })}
            </Badge>
            {rootPool ? (
              <Badge variant="secondary">
                {t("vmOps.online.poolFree", { pool: rootPool.name, free: formatBytes(rootPool.free_bytes) })}
              </Badge>
            ) : null}
          </div>
        ) : null}

        <div className="space-y-2">
          <div className="grid gap-3 sm:grid-cols-3 sm:items-end">
            <Field label={t("vmOps.online.hotPlugVcpus")}>
              <Input type="number" min={1} max={256} value={vcpus} onChange={(e) => setVcpus(e.target.value)} />
            </Field>
            <Field label={t("vmOps.online.hotPlugMemory")}>
              <UnitInput unit={t("units.mib")} type="number" min={64} value={memoryMib} onChange={(e) => setMemoryMib(e.target.value)} />
            </Field>
            <Button
              size="sm"
              disabled={busy || vm.observed_state !== "running" || Boolean(hotPlugError)}
              onClick={() =>
                hotPlugCm.mutate(
                  { vmId: vm.id, vcpus: targetVcpus, memoryMib: targetMemMib, expectedGeneration: vm.generation },
                  {
                    onSuccess: () =>
                      toast({ title: t("vmOps.online.hotPlugQueued"), description: t("vmOps.online.hotPlugQueuedDesc") }),
                    onError: (e) => toast({ variant: "destructive", title: t("vmOps.online.hotPlugFailed"), description: e.message }),
                  }
                )
              }
            >
              {hotPlugCm.isPending ? <Loader2 className="size-3.5 animate-spin" /> : null}
              {t("vmOps.online.applyLiveResize")}
            </Button>
          </div>
          {vm.observed_state === "running" && hotPlugError ? (
            <p className="text-xs font-medium text-destructive">{hotPlugError}</p>
          ) : null}
        </div>

        <div className="space-y-2">
          <div className="grid gap-3 sm:grid-cols-3 sm:items-end">
            <Field label={t("vmOps.online.hotAttachDiskLabel")}>
              <UnitInput unit={t("units.gib")} type="number" min={1} value={attachGib} onChange={(e) => setAttachGib(e.target.value)} />
            </Field>
            <Button
              size="sm"
              variant="outline"
              disabled={busy || Boolean(attachDiskError)}
              onClick={() =>
                attachDisk.mutate(
                  { vmId: vm.id, sizeGib: attachGibNum, expectedGeneration: vm.generation },
                  {
                    onSuccess: () => toast({ title: t("vmOps.online.diskAttachQueued") }),
                    onError: (e) => toast({ variant: "destructive", title: t("vmOps.online.attachFailed"), description: e.message }),
                  }
                )
              }
            >
              <HardDrive className="size-3.5" aria-hidden="true" />
              {t("vmOps.online.hotAttachDiskButton")}
            </Button>

            {rootDisk ? (
              <div className="flex items-end gap-2">
                <Field label={t("vmOps.online.growRootDiskLabel")}>
                  <UnitInput
                    unit={t("units.gib")}
                    type="number"
                    min={Math.ceil(rootDisk.capacity_bytes / GIB) + 1}
                    value={effectiveGrowGib}
                    onChange={(e) => setGrowGib(e.target.value)}
                  />
                </Field>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={busy || Boolean(growDiskError)}
                  onClick={() =>
                    resizeDisk.mutate(
                      {
                        vmId: vm.id,
                        diskId: rootDisk.id,
                        newCapacityGib: growGibNum,
                        expectedGeneration: vm.generation,
                      },
                      {
                        onSuccess: () => toast({ title: t("vmOps.online.diskResizeQueued") }),
                        onError: (e) => toast({ variant: "destructive", title: t("vmOps.online.resizeFailed"), description: e.message }),
                      }
                    )
                  }
                >
                  {t("vmOps.online.growButton")}
                </Button>
              </div>
            ) : null}
          </div>
          {attachDiskError ? <p className="text-xs font-medium text-destructive">{attachDiskError}</p> : null}
          {growDiskError ? <p className="text-xs font-medium text-destructive">{growDiskError}</p> : null}
        </div>

        <div className="space-y-3 border-t pt-4">
          <div className="flex flex-wrap items-end gap-3">
            <Field label={t("vmOps.online.cloneVmName")} className="min-w-48 flex-1">
              <Input value={cloneName} onChange={(e) => setCloneName(e.target.value)} />
            </Field>
            <label className="flex items-center gap-2 pb-2 text-xs">
              <Checkbox checked={linkedClone} onCheckedChange={(c) => setLinkedClone(c === true)} />
              {t("vmOps.online.linkedCloneLabel")}
            </label>
            <Button
              size="sm"
              disabled={busy || !cloneName.trim() || Boolean(cloneError)}
              onClick={() =>
                cloneVm.mutate(
                  { vmId: vm.id, name: cloneName.trim(), linked: linkedClone, expectedGeneration: vm.generation },
                  {
                    onSuccess: () =>
                      toast({
                        title: t("vmOps.online.cloneQueued"),
                        description: t("vmOps.online.cloneQueuedDesc", { source: vm.name, target: cloneName }),
                      }),
                    onError: (e) => toast({ variant: "destructive", title: t("vmOps.online.cloneFailed"), description: e.message }),
                  }
                )
              }
            >
              <Copy className="size-3.5" aria-hidden="true" />
              {t("vmOps.online.cloneVmButton")}
            </Button>
          </div>
          {cloneError ? (
            <Alert variant="destructive">
              <AlertTriangle className="size-4" aria-hidden="true" />
              <AlertDescription className="text-xs">{cloneError}</AlertDescription>
            </Alert>
          ) : null}
        </div>
      </CardContent>
    </Card>
  );
}
