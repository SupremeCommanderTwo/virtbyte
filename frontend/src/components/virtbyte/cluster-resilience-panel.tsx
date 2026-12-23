"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import { Activity, Boxes, Loader2, Plus, RefreshCw, ShieldAlert, ShieldCheck, Trash2 } from "lucide-react";
import type { NodeSummary } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useToast } from "@/hooks/use-toast";
import { useClusters } from "@/queries/clusters";
import { useNodes } from "@/queries/nodes";
import {
  useAffinityRules,
  useApplyAllDrsRecommendations,
  useApplyDrsRecommendation,
  useClusterResiliencePolicy,
  useCreateAffinityRule,
  useCreateResourcePool,
  useDeleteAffinityRule,
  useDeleteResourcePool,
  useDismissDrsRecommendation,
  useDrsRecommendations,
  useEvaluateDrs,
  useHaFailoverEvents,
  useResourcePools,
  useTriggerHaFailover,
  useUpdateClusterResiliencePolicy,
} from "@/queries/resilience";
import { EmptyState } from "./empty-state";
import { Field, UnitInput } from "./form-bits";
import { useI18n } from "./i18n-provider";
import { ProactiveDpmCards } from "./proactive-dpm-cards";
import { SectionHeader } from "./section-header";
import { StatusBadge } from "./status-badge";

function ClusterResiliencePanel({ clusterId, nodes }: { clusterId: string; nodes: NodeSummary[] }) {
  const { t } = useI18n();
  const { toast } = useToast();
  const policyQuery = useClusterResiliencePolicy(clusterId);
  const poolsQuery = useResourcePools(clusterId);
  const rulesQuery = useAffinityRules(clusterId);
  const haEventsQuery = useHaFailoverEvents(clusterId);
  const drsRecsQuery = useDrsRecommendations(clusterId);

  const updatePolicy = useUpdateClusterResiliencePolicy(clusterId);
  const createPool = useCreateResourcePool(clusterId);
  const deletePool = useDeleteResourcePool(clusterId);
  const createRule = useCreateAffinityRule(clusterId);
  const deleteRule = useDeleteAffinityRule(clusterId);
  const triggerHa = useTriggerHaFailover(clusterId);
  const evaluateDrs = useEvaluateDrs(clusterId);
  const applyDrs = useApplyDrsRecommendation(clusterId);
  const applyAllDrs = useApplyAllDrsRecommendations(clusterId);
  const dismissDrs = useDismissDrsRecommendation(clusterId);

  const policy = policyQuery.data;
  const [haDraft, setHaDraft] = React.useState<boolean | null>(null);
  const [drsDraft, setDrsDraft] = React.useState<boolean | null>(null);
  const [admissionDraft, setAdmissionDraft] = React.useState<string | null>(null);
  const [imbalanceDraft, setImbalanceDraft] = React.useState<string | null>(null);
  const [proactiveDraft, setProactiveDraft] = React.useState<boolean | null>(null);
  const [proactiveModeDraft, setProactiveModeDraft] = React.useState<"quarantine" | "evacuate" | null>(null);
  const [dpmDraft, setDpmDraft] = React.useState<boolean | null>(null);
  const [dpmMinDraft, setDpmMinDraft] = React.useState<string | null>(null);
  const [dpmLowDraft, setDpmLowDraft] = React.useState<string | null>(null);
  const [dpmHighDraft, setDpmHighDraft] = React.useState<string | null>(null);
  const [poolName, setPoolName] = React.useState("");
  const [cpuShares, setCpuShares] = React.useState("1000");
  const [ruleName, setRuleName] = React.useState("");
  const [ruleType, setRuleType] = React.useState<"vm_affinity" | "vm_anti_affinity" | "vm_to_host_should" | "vm_to_host_must">("vm_anti_affinity");
  const [ruleVmIds, setRuleVmIds] = React.useState("");
  const [failedNodeId, setFailedNodeId] = React.useState("");

  const haEnabled = haDraft ?? policy?.ha_enabled ?? false;
  const drsEnabled = drsDraft ?? policy?.drs_enabled ?? false;
  const admissionPct = admissionDraft ?? String(policy?.admission_control_percent ?? 25);
  const imbalancePct = imbalanceDraft ?? String(policy?.target_imbalance_percent ?? 15);
  const proactiveEnabled = proactiveDraft ?? policy?.proactive_ha_enabled ?? false;
  const proactiveMode = proactiveModeDraft ?? (policy?.proactive_ha_mode as "quarantine" | "evacuate" | undefined) ?? "evacuate";
  const dpmEnabled = dpmDraft ?? policy?.dpm_enabled ?? false;
  const dpmMinHosts = dpmMinDraft ?? String(policy?.dpm_min_active_hosts ?? 1);
  const dpmLowPct = dpmLowDraft ?? String(policy?.dpm_utilization_low_percent ?? 25);
  const dpmHighPct = dpmHighDraft ?? String(policy?.dpm_utilization_high_percent ?? 75);
  const targetFailoverNode = failedNodeId || nodes[0]?.id || "";

  return (
    <Card>
      <CardHeader className="border-b pb-4">
        <CardTitle className="flex items-center gap-2">
          <ShieldCheck className="size-4 text-primary" aria-hidden="true" />
          {t("platformIdentity.resilience.panelTitle")}
        </CardTitle>
        <CardDescription>{t("platformIdentity.resilience.panelDesc")}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-6 pt-5">
        <div className="space-y-3 rounded-lg border p-4">
          <p className="text-xs font-medium text-muted-foreground">{t("platformIdentity.resilience.policyHeading")}</p>
          <div className="flex flex-wrap gap-6 text-sm">
            <label className="flex items-center gap-2">
              <Checkbox checked={haEnabled} onCheckedChange={(v) => setHaDraft(Boolean(v))} />
              <span>{t("platformIdentity.resilience.enableHa")}</span>
            </label>
            <label className="flex items-center gap-2">
              <Checkbox checked={drsEnabled} onCheckedChange={(v) => setDrsDraft(Boolean(v))} />
              <span>{t("platformIdentity.resilience.enableDrs")}</span>
            </label>
            <label className="flex items-center gap-2">
              <Checkbox checked={proactiveEnabled} onCheckedChange={(v) => setProactiveDraft(Boolean(v))} />
              <span>{t("platformIdentity.resilience.enableProactiveHa")}</span>
            </label>
            <label className="flex items-center gap-2">
              <Checkbox checked={dpmEnabled} onCheckedChange={(v) => setDpmDraft(Boolean(v))} />
              <span>{t("platformIdentity.resilience.enableDpm")}</span>
            </label>
          </div>
          <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-6 sm:items-end">
            <Field label={t("platformIdentity.resilience.haAdmissionReserve")}>
              <UnitInput unit="%" type="number" min={0} max={90} value={admissionPct} onChange={(e) => setAdmissionDraft(e.target.value)} />
            </Field>
            <Field label={t("platformIdentity.resilience.drsTargetImbalance")}>
              <UnitInput unit="%" type="number" min={1} max={95} value={imbalancePct} onChange={(e) => setImbalanceDraft(e.target.value)} />
            </Field>
            <Field label={t("platformIdentity.resilience.proactiveMode")}>
              <Select value={proactiveMode} onValueChange={(v) => setProactiveModeDraft(v as "quarantine" | "evacuate")}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="evacuate">{t("platformIdentity.resilience.modeEvacuate")}</SelectItem>
                  <SelectItem value="quarantine">{t("platformIdentity.resilience.modeQuarantine")}</SelectItem>
                </SelectContent>
              </Select>
            </Field>
            <Field label={t("platformIdentity.resilience.dpmMinActiveHosts")}>
              <Input type="number" min={1} max={64} value={dpmMinHosts} onChange={(e) => setDpmMinDraft(e.target.value)} />
            </Field>
            <Field label={t("platformIdentity.resilience.dpmLowHighPct")}>
              <div className="flex gap-1.5">
                <Input type="number" min={5} max={70} value={dpmLowPct} onChange={(e) => setDpmLowDraft(e.target.value)} />
                <Input type="number" min={50} max={95} value={dpmHighPct} onChange={(e) => setDpmHighDraft(e.target.value)} />
              </div>
            </Field>
            <Button
              size="sm"
              disabled={updatePolicy.isPending}
              onClick={() =>
                updatePolicy.mutate(
                  {
                    ha_enabled: haEnabled,
                    host_monitoring_enabled: true,
                    admission_control_percent: Number(admissionPct),
                    restart_priority: "medium",
                    fencing_mode: "shutdown",
                    drs_enabled: drsEnabled,
                    drs_mode: "manual",
                    drs_migration_threshold: 3,
                    target_imbalance_percent: Number(imbalancePct),
                    proactive_ha_enabled: proactiveEnabled,
                    proactive_ha_mode: proactiveMode,
                    dpm_enabled: dpmEnabled,
                    dpm_mode: "manual",
                    dpm_min_active_hosts: Number(dpmMinHosts) || 1,
                    dpm_utilization_low_percent: Number(dpmLowPct) || 25,
                    dpm_utilization_high_percent: Number(dpmHighPct) || 75,
                  },
                  {
                    onSuccess: () => toast({ title: t("platformIdentity.resilience.toastPolicySaved") }),
                    onError: (e) =>
                      toast({
                        variant: "destructive",
                        title: t("platformIdentity.resilience.toastSaveFailed"),
                        description: e.message,
                      }),
                  }
                )
              }
            >
              {t("platformIdentity.resilience.savePolicy")}
            </Button>
          </div>
        </div>

        <div className="grid gap-4 lg:grid-cols-2">
          <div className="space-y-3 rounded-lg border p-4">
            <p className="text-xs font-medium text-muted-foreground">{t("platformIdentity.resilience.resourcePools")}</p>
            <div className="flex gap-2">
              <Input
                placeholder={t("platformIdentity.resilience.poolNamePlaceholder")}
                value={poolName}
                onChange={(e) => setPoolName(e.target.value)}
              />
              <Input
                className="w-28"
                type="number"
                placeholder={t("platformIdentity.resilience.sharesPlaceholder")}
                value={cpuShares}
                onChange={(e) => setCpuShares(e.target.value)}
              />
              <Button
                size="sm"
                disabled={!poolName.trim() || createPool.isPending}
                onClick={() =>
                  createPool.mutate(
                    { name: poolName.trim(), cpuShares: Number(cpuShares), memoryShares: Number(cpuShares) },
                    {
                      onSuccess: () => {
                        setPoolName("");
                        toast({ title: t("platformIdentity.resilience.toastPoolCreated") });
                      },
                    }
                  )
                }
              >
                <Plus className="size-3.5" />
              </Button>
            </div>
            {(poolsQuery.data ?? []).map((p) => (
              <div key={p.id} className="flex items-center justify-between rounded border px-3 py-1.5 text-xs">
                <span>
                  {p.name} ·{" "}
                  <code className="text-muted-foreground">
                    {t("platformIdentity.resilience.sharesValue", { shares: p.cpu_shares })}
                  </code>
                </span>
                <Button size="icon" variant="ghost" onClick={() => deletePool.mutate(p.id)}>
                  <Trash2 className="size-3.5 text-destructive" />
                </Button>
              </div>
            ))}
          </div>

          <div className="space-y-3 rounded-lg border p-4">
            <p className="text-xs font-medium text-muted-foreground">{t("platformIdentity.resilience.affinityRules")}</p>
            <div className="grid gap-2 sm:grid-cols-2">
              <Input
                placeholder={t("platformIdentity.resilience.ruleNamePlaceholder")}
                value={ruleName}
                onChange={(e) => setRuleName(e.target.value)}
              />
              <Select value={ruleType} onValueChange={(v) => setRuleType(v as typeof ruleType)}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="vm_anti_affinity">{t("platformIdentity.resilience.ruleSeparateVms")}</SelectItem>
                  <SelectItem value="vm_affinity">{t("platformIdentity.resilience.ruleKeepTogether")}</SelectItem>
                  <SelectItem value="vm_to_host_should">{t("platformIdentity.resilience.rulePreferHosts")}</SelectItem>
                  <SelectItem value="vm_to_host_must">{t("platformIdentity.resilience.ruleRequireHosts")}</SelectItem>
                </SelectContent>
              </Select>
            </div>
            <div className="flex gap-2">
              <Input
                placeholder={t("platformIdentity.resilience.vmUuidsPlaceholder")}
                value={ruleVmIds}
                onChange={(e) => setRuleVmIds(e.target.value)}
              />
              <Button
                size="sm"
                disabled={!ruleName.trim() || !ruleVmIds.trim() || createRule.isPending}
                onClick={() =>
                  createRule.mutate(
                    {
                      name: ruleName.trim(),
                      ruleType,
                      vmIds: ruleVmIds.split(",").map((s) => s.trim()).filter(Boolean),
                      nodeIds: targetFailoverNode ? [targetFailoverNode] : [],
                    },
                    {
                      onSuccess: () => {
                        setRuleName("");
                        setRuleVmIds("");
                        toast({ title: t("platformIdentity.resilience.toastRuleCreated") });
                      },
                    }
                  )
                }
              >
                {t("platformIdentity.resilience.addRule")}
              </Button>
            </div>
            {(rulesQuery.data ?? []).map((r) => (
              <div key={r.id} className="flex items-center justify-between rounded border px-3 py-1.5 text-xs">
                <span>
                  {r.name} <Badge variant="outline">{r.rule_type}</Badge>
                </span>
                <Button size="icon" variant="ghost" onClick={() => deleteRule.mutate(r.id)}>
                  <Trash2 className="size-3.5 text-destructive" />
                </Button>
              </div>
            ))}
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border p-4">
          <div className="flex flex-wrap items-center gap-2">
            <Activity className="size-4 text-primary" />
            <span className="text-sm font-medium">{t("platformIdentity.resilience.rebalanceAndFailover")}</span>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <ResourceSelect
              value={targetFailoverNode}
              onValueChange={setFailedNodeId}
              disabled={nodes.length === 0}
              className="w-44"
              placeholder={t("platformIdentity.resilience.chooseHost")}
              options={nodes.map((n) => ({
                value: n.id,
                label: n.name,
                filters: { [t("common.status")]: n.status, [t("nav.sections.clusters")]: n.cluster_name },
                keywords: [n.hostname ?? ""],
              }))}
            />
            <Button
              size="sm"
              variant="outline"
              disabled={!targetFailoverNode || triggerHa.isPending}
              onClick={() =>
                triggerHa.mutate(
                  {
                    failedNodeId: targetFailoverNode,
                    reason: t("platformIdentity.resilience.dryRunReason"),
                    dryRun: true,
                  },
                  {
                    onSuccess: (res) =>
                      toast({
                        title: t("platformIdentity.resilience.toastDryRunTitle"),
                        description: t("platformIdentity.resilience.toastDryRunDesc", {
                          count: res.restarted_vm_ids.length,
                        }),
                      }),
                  }
                )
              }
              className="gap-1.5"
            >
              <ShieldAlert className="size-3.5" />
              {t("platformIdentity.resilience.dryRunHaFailover")}
            </Button>
            <Button
              size="sm"
              disabled={evaluateDrs.isPending}
              onClick={() =>
                evaluateDrs.mutate(undefined, {
                  onSuccess: (res) =>
                    toast({
                      title: t("platformIdentity.resilience.toastDrsTitle", { skew: res.current_imbalance_percent }),
                      description: t("platformIdentity.resilience.toastDrsDesc", { count: res.recommendations.length }),
                    }),
                })
              }
              className="gap-1.5"
            >
              {evaluateDrs.isPending ? <Loader2 className="size-3.5 animate-spin" /> : <RefreshCw className="size-3.5" />}
              {t("platformIdentity.resilience.evaluateDrs")}
            </Button>
            {(drsRecsQuery.data ?? []).some((rec) => rec.status === "proposed") ? (
              <Button
                size="sm"
                variant="outline"
                disabled={applyAllDrs.isPending}
                onClick={() =>
                  applyAllDrs.mutate(undefined, {
                    onSuccess: () => toast({ title: t("platformIdentity.resilience.toastDrsAppliedAll") }),
                  })
                }
              >
                {applyAllDrs.isPending ? <Loader2 className="size-3.5 animate-spin" /> : null}
                {t("platformIdentity.resilience.applyAllDrs")}
              </Button>
            ) : null}
          </div>
        </div>

        {(drsRecsQuery.data ?? []).length > 0 ? (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>{t("platformIdentity.resilience.colVm")}</TableHead>
                <TableHead>{t("platformIdentity.resilience.colReason")}</TableHead>
                <TableHead>{t("common.status")}</TableHead>
                <TableHead className="text-right">{t("platformIdentity.resilience.colAction")}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {(drsRecsQuery.data ?? []).slice(0, 5).map((rec) => (
                <TableRow key={rec.id}>
                  <TableCell className="font-mono text-xs">{rec.vm_id.slice(0, 8)}</TableCell>
                  <TableCell className="text-xs">{rec.reason}</TableCell>
                  <TableCell>
                    <StatusBadge status={rec.status} />
                  </TableCell>
                  <TableCell className="text-right space-x-1">
                    {rec.status === "proposed" ? (
                      <>
                        <Button size="sm" variant="outline" onClick={() => applyDrs.mutate(rec.id)}>
                          {t("platformIdentity.resilience.apply")}
                        </Button>
                        <Button size="sm" variant="ghost" onClick={() => dismissDrs.mutate(rec.id)}>
                          {t("platformIdentity.resilience.dismiss")}
                        </Button>
                      </>
                    ) : null}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        ) : null}

        {(haEventsQuery.data ?? []).length > 0 ? (
          <div className="space-y-1 text-xs">
            <p className="font-medium text-muted-foreground">{t("platformIdentity.resilience.recentHaEvents")}</p>
            {(haEventsQuery.data ?? []).slice(0, 3).map((ev) => (
              <div key={ev.id} className="flex items-center justify-between rounded border px-3 py-1.5">
                <span>
                  {t("platformIdentity.resilience.haEventSummary", {
                    nodeId: ev.failed_node_id.slice(0, 8),
                    count: ev.restarted_vm_ids.length,
                    fencing: ev.fencing_state,
                  })}
                </span>
                <span className="text-muted-foreground">{ev.reason}</span>
              </div>
            ))}
          </div>
        ) : null}
      </CardContent>
    </Card>
  );
}

export function ClusterResilienceSection() {
  const { t } = useI18n();
  const clustersQuery = useClusters();
  const clusters = clustersQuery.data ?? [];
  const [selectedClusterId, setSelectedClusterId] = React.useState("");
  const activeClusterId = selectedClusterId || clusters[0]?.id || "";
  const nodesQuery = useNodes(activeClusterId || undefined, { enabled: Boolean(activeClusterId) });
  const nodes = nodesQuery.data ?? [];

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.platform")}
        title={t("nav.sections.cluster-resilience")}
        description={t("sections.descriptions.cluster-resilience")}
        actions={
          clusters.length > 0 ? (
            <ResourceSelect
              value={activeClusterId}
              onValueChange={setSelectedClusterId}
              className="w-56"
              placeholder={t("platformIdentity.resilience.chooseCluster")}
              options={clusters.map((cluster) => ({ value: cluster.id, label: cluster.name }))}
            />
          ) : null
        }
      />

      {!activeClusterId ? (
        <EmptyState
          icon={Boxes}
          title={t("platformIdentity.resilience.emptyClustersTitle")}
          description={t("platformIdentity.resilience.emptyClustersDesc")}
        />
      ) : (
        <div className="space-y-6">
          <ClusterResiliencePanel clusterId={activeClusterId} nodes={nodes} />
          <ProactiveDpmCards clusterId={activeClusterId} nodes={nodes} />
        </div>
      )}
    </div>
  );
}
