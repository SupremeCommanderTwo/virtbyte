"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import { ArrowRightLeft, Loader2, ShieldAlert, ShieldCheck } from "lucide-react";
import type { ManagedVm, NodeSummary } from "@/api/types";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";

import { useToast } from "@/hooks/use-toast";
import { useNodes } from "@/queries/nodes";
import { usePlacementCapacity } from "@/queries/provisioning";
import {
  useDisableFaultTolerance,
  useEnableFaultTolerance,
  useFailoverFaultTolerance,
  useFaultTolerance,
  useLiveMigrateVm,
  useVmMigrations,
} from "@/queries/resilience";
import { Field, UnitInput } from "./form-bits";
import { useI18n } from "./i18n-provider";
import { StatusBadge } from "./status-badge";

export function VmResilienceCard({ projectId, vm }: { projectId: string; vm: ManagedVm }) {
  const { t, formatBytes } = useI18n();
  const { toast } = useToast();
  const nodesQuery = useNodes();
  const capacityQuery = usePlacementCapacity(projectId);
  const peerNodes = (nodesQuery.data ?? []).filter(
    (n: NodeSummary) => n.id !== vm.node_id && (n.status === "online" || n.status === "degraded")
  );
  const eligiblePeers = peerNodes.filter((n: NodeSummary) => !n.maintenance);

  const [targetNodeId, setTargetNodeId] = React.useState("");
  const [bandwidthMbps, setBandwidthMbps] = React.useState("0");
  const [requireShared, setRequireShared] = React.useState(true);
  const [postCopy, setPostCopy] = React.useState(false);

  const selectedNode = targetNodeId || eligiblePeers[0]?.id || peerNodes[0]?.id || "";
  const selectedPeerSummary = peerNodes.find((n: NodeSummary) => n.id === selectedNode);
  const selectedPeerCapacity = capacityQuery.data?.nodes.find((n) => n.id === selectedNode);
  const migrationTargetError = (() => {
    if (!selectedNode) return null;
    if (selectedPeerSummary?.maintenance) {
      return t("vmOps.resilience.targetMaintenanceError", { host: selectedPeerSummary.name });
    }
    if (selectedPeerCapacity) {
      if (selectedPeerCapacity.available_memory_bytes < vm.memory_bytes) {
        return t("vmOps.resilience.targetNoMemoryError", {
          host: selectedPeerCapacity.name,
          free: formatBytes(selectedPeerCapacity.available_memory_bytes),
          needed: formatBytes(vm.memory_bytes),
        });
      }
      if (selectedPeerCapacity.available_vcpus < vm.vcpus) {
        return t("vmOps.resilience.targetNoCpusError", {
          host: selectedPeerCapacity.name,
          free: selectedPeerCapacity.available_vcpus,
          used: vm.vcpus,
        });
      }
    }
    return null;
  })();
  const migrationsQuery = useVmMigrations(projectId, vm.id);
  const ftQuery = useFaultTolerance(projectId, vm.id);

  const liveMigrate = useLiveMigrateVm(projectId, vm.id);
  const enableFt = useEnableFaultTolerance(projectId, vm.id);
  const failoverFt = useFailoverFaultTolerance(projectId, vm.id);
  const disableFt = useDisableFaultTolerance(projectId, vm.id);

  const ftPair = ftQuery.data ?? null;
  const ftActive = ftPair !== null && ftPair.state !== "disabled";

  return (
    <Card>
      <CardHeader className="border-b pb-4">
        <CardTitle className="flex items-center gap-2 text-base">
          <ArrowRightLeft className="size-4 text-primary" aria-hidden="true" />
          {t("vmOps.resilience.title")}
        </CardTitle>
        <CardDescription>{t("vmOps.resilience.subtitle")}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-5 pt-5">
        <div className="space-y-3">
          <p className="text-xs font-medium text-muted-foreground">{t("vmOps.resilience.migrationSectionTitle")}</p>
          <div className="grid gap-3 sm:grid-cols-3 sm:items-end">
            <Field label={t("vmOps.resilience.targetHostLabel")}>
              <ResourceSelect
                value={selectedNode}
                onValueChange={setTargetNodeId}
                disabled={peerNodes.length === 0}
                placeholder={peerNodes.length === 0 ? t("vmOps.resilience.noHealthyPeerHost") : t("vmOps.resilience.chooseHost")}
                title={t("vmOps.resilience.targetHostLabel")}
                options={peerNodes.map((node: NodeSummary) => {
                  const cap = capacityQuery.data?.nodes.find((c) => c.id === node.id);
                  const disabled = node.maintenance || (cap != null && (cap.available_vcpus < vm.vcpus || cap.available_memory_bytes < vm.memory_bytes));
                  const note = node.maintenance
                    ? t("vmOps.resilience.maintenanceSuffix")
                    : cap
                      ? t("vmOps.resilience.peerHeadroomSuffix", {
                        vcpus: cap.available_vcpus,
                        memory: formatBytes(cap.available_memory_bytes),
                      })
                      : "";
                  return ({
                    value: node.id,
                    label: `${node.name}${note}`,
                    disabled: disabled,
                    filters: { [t("common.status")]: node.status, [t("nav.sections.clusters")]: node.cluster_name },
                    keywords: [node.hostname ?? ""],
                  });
                })}
              />
            </Field>
            <Field label={t("vmOps.resilience.maxBandwidthLabel")}>
              <UnitInput
                unit={t("vmOps.resilience.mbpsUnit")}
                type="number"
                min={0}
                value={bandwidthMbps}
                onChange={(e) => setBandwidthMbps(e.target.value)}
              />
            </Field>
            <Button
              size="sm"
              disabled={!selectedNode || liveMigrate.isPending || vm.observed_state !== "running" || ftActive || Boolean(migrationTargetError)}
              onClick={() =>
                liveMigrate.mutate(
                  {
                    targetNodeId: selectedNode,
                    expectedGeneration: vm.generation,
                    bandwidthMbps: Number(bandwidthMbps),
                    requireSharedStorage: requireShared,
                    postCopy,
                  },
                  {
                    onSuccess: () =>
                      toast({
                        title: t("vmOps.resilience.migrationQueued"),
                        description: t("vmOps.resilience.migrationQueuedDesc", { target: selectedNode }),
                      }),
                    onError: (e) =>
                      toast({ variant: "destructive", title: t("vmOps.resilience.migrationRefused"), description: e.message }),
                  }
                )
              }
            >
              {liveMigrate.isPending ? <Loader2 className="size-3.5 animate-spin" /> : null}
              {t("vmOps.resilience.migrateVmButton")}
            </Button>
          </div>
          <div className="flex flex-wrap gap-4 text-xs">
            <label className="flex items-center gap-2">
              <Checkbox checked={requireShared} onCheckedChange={(v) => setRequireShared(Boolean(v))} />
              <span>{t("vmOps.resilience.requireSharedStorage")}</span>
            </label>
            <label className="flex items-center gap-2">
              <Checkbox checked={postCopy} onCheckedChange={(v) => setPostCopy(Boolean(v))} />
              <span>{t("vmOps.resilience.enablePostCopy")}</span>
            </label>
          </div>
          {migrationTargetError ? (
            <p className="text-xs font-medium text-destructive">{migrationTargetError}</p>
          ) : null}
          {(migrationsQuery.data ?? []).length > 0 ? (
            <div className="space-y-1 rounded-md border p-2.5 text-xs">
              {(migrationsQuery.data ?? []).slice(0, 3).map((mig) => (
                <div key={mig.id} className="flex items-center justify-between gap-2">
                  <span className="font-mono text-[11px]">{mig.target_node_id.slice(0, 8)}</span>
                  <StatusBadge status={mig.state} />
                </div>
              ))}
            </div>
          ) : null}
        </div>

        <div className="space-y-3 border-t pt-4">
          <div className="flex items-center justify-between gap-2">
            <p className="text-xs font-medium text-muted-foreground">{t("vmOps.resilience.ftSectionTitle")}</p>
            {ftPair ? <StatusBadge status={ftPair.state} /> : null}
          </div>
          <Alert>
            <ShieldAlert className="size-4" />
            <AlertTitle className="text-xs">{t("vmOps.resilience.ftAlertTitle")}</AlertTitle>
            <AlertDescription className="text-xs">{t("vmOps.resilience.ftAlertDesc")}</AlertDescription>
          </Alert>
          {ftActive ? (
            <div className="flex flex-wrap items-center gap-2">
              <Button
                size="sm"
                variant="outline"
                disabled={failoverFt.isPending}
                onClick={() =>
                  failoverFt.mutate(vm.generation, {
                    onSuccess: () => toast({ title: t("vmOps.resilience.failoverQueued") }),
                    onError: (e) => toast({ variant: "destructive", title: t("vmOps.resilience.failoverFailed"), description: e.message }),
                  })
                }
              >
                {t("vmOps.resilience.promoteSecondary")}
              </Button>
              <Button
                size="sm"
                variant="ghost"
                disabled={disableFt.isPending}
                onClick={() =>
                  disableFt.mutate(undefined, {
                    onSuccess: () => toast({ title: t("vmOps.resilience.disableFtQueued") }),
                    onError: (e) => toast({ variant: "destructive", title: t("vmOps.resilience.disableFailed"), description: e.message }),
                  })
                }
              >
                {t("vmOps.resilience.disableFtButton")}
              </Button>
            </div>
          ) : (
            <Button
              size="sm"
              variant="outline"
              disabled={!selectedNode || enableFt.isPending || vm.observed_state !== "running"}
              onClick={() =>
                enableFt.mutate(
                  { secondaryNodeId: selectedNode, expectedGeneration: vm.generation },
                  {
                    onSuccess: () => toast({ title: t("vmOps.resilience.ftEnableQueued") }),
                    onError: (e) => toast({ variant: "destructive", title: t("vmOps.resilience.ftEnableFailed"), description: e.message }),
                  }
                )
              }
              className="gap-1.5"
            >
              <ShieldCheck className="size-3.5" />
              {t("vmOps.resilience.enableColoButton", {
                host: peerNodes.find((n) => n.id === selectedNode)?.name ?? t("vmOps.resilience.peerHostFallback"),
              })}
            </Button>
          )}
        </div>
      </CardContent>
    </Card>
  );
}
