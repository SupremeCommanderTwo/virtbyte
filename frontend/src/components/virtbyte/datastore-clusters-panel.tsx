"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import {
  AlertTriangle,
  ArrowRightLeft,
  CheckCircle2,
  Database,
  Layers,
  Loader2,
  Plus,
  RefreshCw,
  ShieldAlert,
  Trash2,
  Wrench,
} from "lucide-react";
import type { Cluster, DatastoreClusterView, PoolItem } from "@/api/types";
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
import { Progress } from "@/components/ui/progress";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useToast } from "@/hooks/use-toast";
import {
  useApplyAllSdrsRecommendations,
  useApplySdrsRecommendation,
  useCreateDatastoreCluster,
  useCreateStorageAffinityRule,
  useDatastoreClusters,
  useDeleteDatastoreCluster,
  useDeleteStorageAffinityRule,
  useDismissSdrsRecommendation,
  useEvaluateSdrs,
  useRemoveDatastoreMember,
  useSdrsRecommendations,
  useStorageCompliance,
  useUpsertDatastoreMember,
} from "@/queries/storage-clusters";
import { QueryErrorState } from "@/components/virtbyte/query-error-state";
import { EmptyState } from "./empty-state";
import { Field } from "./form-bits";
import { useI18n } from "./i18n-provider";
import { StatusBadge } from "./status-badge";

export function DatastoreClustersPanel({
  admin,
  pools,
  clusters,
}: {
  admin: boolean;
  pools: PoolItem[];
  clusters: Cluster[];
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const dcQuery = useDatastoreClusters();
  const createDc = useCreateDatastoreCluster();
  const deleteDc = useDeleteDatastoreCluster();

  const [createOpen, setCreateOpen] = React.useState(false);
  const [name, setName] = React.useState("");
  const [clusterId, setClusterId] = React.useState("none");
  const [sdrsMode, setSdrsMode] = React.useState<"manual" | "automated">("manual");
  const [thresholdPct, setThresholdPct] = React.useState("80");
  const [imbalancePct, setImbalancePct] = React.useState("15");

  const datastores = dcQuery.data ?? [];

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader className="flex flex-row items-center justify-between gap-4 border-b pb-4">
          <div className="flex items-center gap-2">
            <Layers className="size-4 text-primary" aria-hidden="true" />
            <div>
              <CardTitle>{t("storageNetwork.dc.cardTitle")}</CardTitle>
              <CardDescription>{t("storageNetwork.dc.cardDescription")}</CardDescription>
            </div>
          </div>
          {admin ? (
            <Button size="sm" onClick={() => setCreateOpen(true)} className="gap-1.5">
              <Plus className="size-4" aria-hidden="true" />
              {t("storageNetwork.dc.newCluster")}
            </Button>
          ) : null}
        </CardHeader>
        <CardContent className="space-y-4 pt-4">
          {dcQuery.isError && <QueryErrorState query={dcQuery} />}
          {dcQuery.isError && dcQuery.data === undefined ? null : dcQuery.isLoading ? (
            <div className="flex items-center gap-2 py-6 text-sm text-muted-foreground">
              <Loader2 className="size-4 animate-spin" aria-hidden="true" />
              {t("storageNetwork.dc.loading")}
            </div>
          ) : datastores.length === 0 ? (
            <EmptyState
              icon={Database}
              title={t("storageNetwork.dc.emptyTitle")}
              description={t("storageNetwork.dc.emptyDescription")}
            />
          ) : (
            datastores.map((dc) => (
              <DatastoreClusterCard
                key={dc.id}
                dc={dc}
                admin={admin}
                pools={pools}
                onDelete={() =>
                  deleteDc.mutate(dc.id, {
                    onSuccess: () => toast({ title: t("storageNetwork.dc.deletedToast") }),
                  })
                }
              />
            ))
          )}
        </CardContent>
      </Card>

      {admin ? (
        <Dialog open={createOpen} onOpenChange={setCreateOpen}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>{t("storageNetwork.dc.createTitle")}</DialogTitle>
              <DialogDescription>{t("storageNetwork.dc.createDescription")}</DialogDescription>
            </DialogHeader>
            <form
              className="space-y-4"
              onSubmit={(e) => {
                e.preventDefault();
                if (!name.trim()) return;
                createDc.mutate(
                  {
                    name: name.trim(),
                    cluster_id: clusterId === "none" ? null : clusterId,
                    sdrs_enabled: true,
                    sdrs_mode: sdrsMode,
                    space_utilization_threshold_pct: Number(thresholdPct) || 80,
                    max_imbalance_pct: Number(imbalancePct) || 15,
                  },
                  {
                    onSuccess: () => {
                      toast({ title: t("storageNetwork.dc.createdToast"), description: name.trim() });
                      setName("");
                      setCreateOpen(false);
                    },
                    onError: (err) =>
                      toast({
                        variant: "destructive",
                        title: t("storageNetwork.dc.createErrorTitle"),
                        description:
                          err instanceof Error ? err.message : t("storageNetwork.dc.createErrorFallback"),
                      }),
                  }
                );
              }}
            >
              <Field label={t("storageNetwork.dc.clusterNameLabel")} htmlFor="dc-name" required>
                <Input
                  id="dc-name"
                  value={name}
                  placeholder="tier1-nvme-cluster"
                  onChange={(e) => setName(e.target.value)}
                />
              </Field>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label={t("storageNetwork.dc.computeScopeLabel")}>
                  <ResourceSelect
                    value={clusterId}
                    onValueChange={setClusterId}
                    title={t("storageNetwork.dc.computeScopeLabel")}
                    options={[
                      { value: "none", label: t("storageNetwork.dc.globalScope") },
                      ...clusters.map((c) => ({ value: c.id, label: c.name })),
                    ]}
                  />
                </Field>
                <Field label={t("storageNetwork.dc.sdrsAutomationLabel")}>
                  <Select value={sdrsMode} onValueChange={(v) => setSdrsMode(v as "manual" | "automated")}>
                    <SelectTrigger>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="manual">{t("storageNetwork.dc.sdrsManual")}</SelectItem>
                      <SelectItem value="automated">{t("storageNetwork.dc.sdrsAutomated")}</SelectItem>
                    </SelectContent>
                  </Select>
                </Field>
              </div>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label={t("storageNetwork.dc.spaceThresholdLabel")} htmlFor="dc-thresh">
                  <Input
                    id="dc-thresh"
                    type="number"
                    min={50}
                    max={99}
                    value={thresholdPct}
                    onChange={(e) => setThresholdPct(e.target.value)}
                  />
                </Field>
                <Field label={t("storageNetwork.dc.maxImbalanceLabel")} htmlFor="dc-imbal">
                  <Input
                    id="dc-imbal"
                    type="number"
                    min={1}
                    max={50}
                    value={imbalancePct}
                    onChange={(e) => setImbalancePct(e.target.value)}
                  />
                </Field>
              </div>
              <DialogFooter className="pt-2">
                <Button type="button" variant="outline" onClick={() => setCreateOpen(false)}>
                  {t("common.cancel")}
                </Button>
                <Button type="submit" disabled={!name.trim() || createDc.isPending}>
                  {t("storageNetwork.dc.createSubmit")}
                </Button>
              </DialogFooter>
            </form>
          </DialogContent>
        </Dialog>
      ) : null}
    </div>
  );
}

function DatastoreClusterCard({
  dc,
  admin,
  pools,
  onDelete,
}: {
  dc: DatastoreClusterView;
  admin: boolean;
  pools: PoolItem[];
  onDelete: () => void;
}) {
  const { t, formatBytes } = useI18n();
  const { toast } = useToast();
  const upsertMember = useUpsertDatastoreMember(dc.id);
  const removeMember = useRemoveDatastoreMember(dc.id);
  const evaluateSdrs = useEvaluateSdrs(dc.id);
  const recsQuery = useSdrsRecommendations(dc.id);
  const applyRec = useApplySdrsRecommendation(dc.id);
  const applyAllRecs = useApplyAllSdrsRecommendations(dc.id);
  const dismissRec = useDismissSdrsRecommendation(dc.id);
  const createRule = useCreateStorageAffinityRule(dc.id);
  const deleteRule = useDeleteStorageAffinityRule(dc.id);

  const [selectedPoolId, setSelectedPoolId] = React.useState("");
  const [ruleName, setRuleName] = React.useState("");
  const [ruleType, setRuleType] = React.useState<"vmdk_anti_affinity" | "vm_anti_affinity">("vmdk_anti_affinity");
  const [ruleVmIds, setRuleVmIds] = React.useState("");

  const memberIds = React.useMemo(() => new Set(dc.members.map((m) => m.pool_id)), [dc.members]);
  const availablePools = pools.filter((p) => !memberIds.has(p.id));
  const recs = recsQuery.data ?? [];
  const pendingRecs = recs.filter((r) => r.status === "PENDING");

  return (
    <div className="space-y-4 rounded-xl border bg-muted/20 p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <span className="text-sm font-semibold">{dc.name}</span>
            <Badge variant="outline">{dc.sdrs_mode}</Badge>
            <Badge variant={dc.imbalance_pct > dc.max_imbalance_pct ? "destructive" : "secondary"}>
              {t("storageNetwork.dc.imbalanceBadge", {
                pct: dc.imbalance_pct.toFixed(1),
                limit: dc.max_imbalance_pct,
              })}
            </Badge>
            {pendingRecs.length > 0 ? (
              <Badge>{t("storageNetwork.dc.sdrsPendingBadge", { count: pendingRecs.length })}</Badge>
            ) : null}
          </div>
          <p className="text-xs text-muted-foreground">
            {t("storageNetwork.dc.capacitySummary", {
              total: formatBytes(dc.total_capacity_bytes),
              free: formatBytes(dc.total_available_bytes),
              util: dc.utilization_pct.toFixed(1),
              threshold: dc.space_utilization_threshold_pct,
            })}
          </p>
        </div>

        {admin ? (
          <div className="flex flex-wrap items-center gap-2">
            <Button
              size="sm"
              variant="outline"
              disabled={evaluateSdrs.isPending}
              onClick={() =>
                evaluateSdrs.mutate(undefined, {
                  onSuccess: (res) =>
                    toast({
                      title: t("storageNetwork.dc.evalCompleteTitle"),
                      description: t("storageNetwork.dc.evalCompleteDesc", {
                        pct: res.imbalance_pct.toFixed(1),
                        count: res.generated,
                      }),
                    }),
                })
              }
              className="gap-1.5"
            >
              <RefreshCw className="size-3.5" aria-hidden="true" />
              {t("storageNetwork.dc.evaluateSdrs")}
            </Button>
            <Button size="sm" variant="ghost" onClick={onDelete}>
              <Trash2 className="size-3.5 text-destructive" aria-hidden="true" />
            </Button>
          </div>
        ) : null}
      </div>

      {dc.members.length > 0 ? (
        <div className="overflow-hidden rounded-lg border bg-card">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="pl-4">{t("storageNetwork.dc.colMemberPool")}</TableHead>
                <TableHead>{t("storageNetwork.dc.colType")}</TableHead>
                <TableHead>{t("storageNetwork.dc.colUtilization")}</TableHead>
                <TableHead>{t("storageNetwork.dc.colMaintenance")}</TableHead>
                {admin ? <TableHead className="pr-4 text-right">{t("storageNetwork.dc.colRemove")}</TableHead> : null}
              </TableRow>
            </TableHeader>
            <TableBody>
              {dc.members.map((m) => (
                <TableRow key={m.id}>
                  <TableCell className="pl-4 font-medium">{m.pool_name}</TableCell>
                  <TableCell>
                    <Badge variant="outline" className="font-mono text-[10px]">
                      {m.pool_type}
                    </Badge>
                  </TableCell>
                  <TableCell className="min-w-44">
                    <div className="space-y-1">
                      <div className="flex justify-between text-[11px] text-muted-foreground">
                        <span>{m.utilization_pct.toFixed(1)}%</span>
                        <span>{t("storageNetwork.dc.freeLabel", { free: formatBytes(m.available_bytes) })}</span>
                      </div>
                      <Progress value={Math.min(100, m.utilization_pct)} className="h-1.5" />
                    </div>
                  </TableCell>
                  <TableCell>
                    <div className="flex items-center gap-2 text-xs">
                      <Switch
                        checked={m.maintenance_mode}
                        disabled={!admin || upsertMember.isPending}
                        onCheckedChange={(checked) =>
                          upsertMember.mutate(
                            { pool_id: m.pool_id, maintenance_mode: checked, weight: m.weight },
                            {
                              onSuccess: () =>
                                toast({
                                  title: checked
                                    ? t("storageNetwork.dc.maintEnabledToast")
                                    : t("storageNetwork.dc.maintExitedToast"),
                                  description: m.pool_name,
                                }),
                            }
                          )
                        }
                      />
                      {m.maintenance_mode ? (
                        <Badge variant="secondary" className="gap-1 text-[10px]">
                          <Wrench className="size-3" aria-hidden="true" />
                          {t("storageNetwork.dc.maintBadge")}
                        </Badge>
                      ) : (
                        <span className="text-muted-foreground">{t("storageNetwork.dc.activeLabel")}</span>
                      )}
                    </div>
                  </TableCell>
                  {admin ? (
                    <TableCell className="pr-4 text-right">
                      <Button size="sm" variant="ghost" onClick={() => removeMember.mutate(m.pool_id)}>
                        <Trash2 className="size-3.5 text-destructive" aria-hidden="true" />
                      </Button>
                    </TableCell>
                  ) : null}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      ) : null}

      {admin && availablePools.length > 0 ? (
        <div className="flex flex-wrap items-center gap-2">
          <ResourceSelect
            value={selectedPoolId}
            onValueChange={setSelectedPoolId}
            className="h-8 w-64 text-xs"
            placeholder={t("storageNetwork.dc.addPoolPlaceholder")}
            options={availablePools.map((pool) => ({
              value: pool.id,
              label: `${pool.name} (${pool.node_name} · ${pool.type})`,
              filters: { [t("workloads.colNode")]: pool.node_name, [t("storageNetwork.dc.colType")]: pool.type },
            }))}
          />
          <Button
            size="sm"
            variant="outline"
            disabled={!selectedPoolId || upsertMember.isPending}
            onClick={() => {
              if (!selectedPoolId) return;
              upsertMember.mutate(
                { pool_id: selectedPoolId, maintenance_mode: false },
                {
                  onSuccess: () => {
                    toast({ title: t("storageNetwork.dc.poolAddedToast") });
                    setSelectedPoolId("");
                  },
                }
              );
            }}
          >
            {t("storageNetwork.dc.addPool")}
          </Button>
        </div>
      ) : null}

      {recs.length > 0 ? (
        <div className="space-y-2 rounded-lg border bg-card p-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-xs font-semibold">{t("storageNetwork.dc.sdrsRecsTitle")}</p>
            {admin && pendingRecs.length > 0 ? (
              <Button
                size="sm"
                variant="outline"
                disabled={applyAllRecs.isPending}
                onClick={() =>
                  applyAllRecs.mutate(undefined, {
                    onSuccess: () => toast({ title: t("storageNetwork.dc.applyAllToast") }),
                    onError: (err) =>
                      toast({
                        variant: "destructive",
                        title: t("storageNetwork.dc.applyErrorTitle"),
                        description:
                          err instanceof Error ? err.message : t("storageNetwork.dc.applyErrorFallback"),
                      }),
                  })
                }
              >
                {t("storageNetwork.dc.applyAll")}
              </Button>
            ) : null}
          </div>
          <div className="divide-y">
            {recs.slice(0, 6).map((rec) => (
              <div key={rec.id} className="flex flex-wrap items-center justify-between gap-2 py-2 text-xs">
                <div>
                  <div className="flex items-center gap-2">
                    <ArrowRightLeft className="size-3.5 text-primary" aria-hidden="true" />
                    <span className="font-medium">{rec.volume_name ?? rec.disk_id.slice(0, 8)}</span>
                    <span className="text-muted-foreground">
                      {rec.source_pool_name ?? rec.source_pool_id.slice(0, 8)} ({rec.source_util_pct.toFixed(0)}%) →{" "}
                      {rec.target_pool_name ?? rec.target_pool_id.slice(0, 8)} ({rec.target_util_pct.toFixed(0)}%)
                    </span>
                    <StatusBadge status={rec.status} />
                  </div>
                  <p className="text-muted-foreground">{rec.reason}</p>
                </div>
                {admin && rec.status === "PENDING" ? (
                  <div className="flex items-center gap-1.5">
                    <Button
                      size="sm"
                      disabled={applyRec.isPending}
                      onClick={() =>
                        applyRec.mutate(rec.id, {
                          onSuccess: () => toast({ title: t("storageNetwork.dc.applySuccessToast") }),
                          onError: (err) =>
                            toast({
                              variant: "destructive",
                              title: t("storageNetwork.dc.applyErrorTitle"),
                              description:
                                err instanceof Error ? err.message : t("storageNetwork.dc.applyErrorFallback"),
                            }),
                        })
                      }
                    >
                      {t("storageNetwork.dc.apply")}
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={dismissRec.isPending}
                      onClick={() => dismissRec.mutate(rec.id)}
                    >
                      {t("storageNetwork.dc.dismiss")}
                    </Button>
                  </div>
                ) : null}
              </div>
            ))}
          </div>
        </div>
      ) : null}

      <div className="space-y-2 rounded-lg border bg-card p-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="text-xs font-semibold">
            {t("storageNetwork.dc.affinityRulesTitle", { count: dc.affinity_rules.length })}
          </p>
        </div>
        {dc.affinity_rules.length > 0 ? (
          <div className="space-y-1">
            {dc.affinity_rules.map((r) => (
              <div key={r.id} className="flex items-center justify-between text-xs">
                <div className="flex items-center gap-2">
                  <Badge variant="outline">{r.rule_type}</Badge>
                  <span className="font-medium">{r.name}</span>
                  <span className="text-muted-foreground">
                    {t("storageNetwork.dc.ruleVmCount", { count: r.vm_ids.length })}
                  </span>
                </div>
                {admin ? (
                  <Button size="sm" variant="ghost" onClick={() => deleteRule.mutate(r.id)}>
                    <Trash2 className="size-3.5 text-destructive" aria-hidden="true" />
                  </Button>
                ) : null}
              </div>
            ))}
          </div>
        ) : null}
        {admin ? (
          <div className="flex flex-wrap items-center gap-2 pt-1">
            <Input
              className="h-8 w-40 text-xs"
              placeholder={t("storageNetwork.dc.ruleNamePlaceholder")}
              value={ruleName}
              onChange={(e) => setRuleName(e.target.value)}
            />
            <Select value={ruleType} onValueChange={(v) => setRuleType(v as "vmdk_anti_affinity" | "vm_anti_affinity")}>
              <SelectTrigger className="h-8 w-44 text-xs">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="vmdk_anti_affinity">{t("storageNetwork.dc.ruleVmdkAntiAffinity")}</SelectItem>
                <SelectItem value="vm_anti_affinity">{t("storageNetwork.dc.ruleVmAntiAffinity")}</SelectItem>
              </SelectContent>
            </Select>
            <Input
              className="h-8 flex-1 text-xs"
              placeholder={t("storageNetwork.dc.ruleVmIdsPlaceholder")}
              value={ruleVmIds}
              onChange={(e) => setRuleVmIds(e.target.value)}
            />
            <Button
              size="sm"
              variant="outline"
              disabled={!ruleName.trim() || !ruleVmIds.trim() || createRule.isPending}
              onClick={() => {
                const vmIds = ruleVmIds
                  .split(",")
                  .map((s) => s.trim())
                  .filter(Boolean);
                if (vmIds.length === 0) return;
                createRule.mutate(
                  { name: ruleName.trim(), rule_type: ruleType, vm_ids: vmIds },
                  {
                    onSuccess: () => {
                      toast({ title: t("storageNetwork.dc.ruleAddedToast") });
                      setRuleName("");
                      setRuleVmIds("");
                    },
                    onError: (err) =>
                      toast({
                        variant: "destructive",
                        title: t("storageNetwork.dc.ruleErrorTitle"),
                        description: err instanceof Error ? err.message : t("storageNetwork.dc.ruleErrorFallback"),
                      }),
                  }
                );
              }}
            >
              {t("storageNetwork.dc.addRule")}
            </Button>
          </div>
        ) : null}
      </div>
    </div>
  );
}

export function PolicyComplianceCard({ projectId }: { projectId?: string }) {
  const { t } = useI18n();
  const complianceQuery = useStorageCompliance(projectId);
  const summary = complianceQuery.data;

  return (
    <Card>
      <CardHeader className="flex flex-row items-center justify-between gap-4 border-b pb-4">
        <div className="flex items-center gap-2">
          <ShieldAlert className="size-4 text-primary" aria-hidden="true" />
          <div>
            <CardTitle>{t("storageNetwork.compliance.cardTitle")}</CardTitle>
            <CardDescription>{t("storageNetwork.compliance.cardDescription")}</CardDescription>
          </div>
        </div>
        {summary ? (
          <div className="flex items-center gap-2 text-xs">
            <Badge variant="outline" className="gap-1 text-status-good">
              <CheckCircle2 className="size-3.5" aria-hidden="true" />
              {t("storageNetwork.compliance.compliantCount", { count: summary.compliant_count })}
            </Badge>
            {summary.drifted_count > 0 ? (
              <Badge variant="destructive" className="gap-1">
                <AlertTriangle className="size-3.5" aria-hidden="true" />
                {t("storageNetwork.compliance.driftedCount", { count: summary.drifted_count })}
              </Badge>
            ) : null}
          </div>
        ) : null}
      </CardHeader>
      <CardContent className="p-0">
        {complianceQuery.isError && <QueryErrorState query={complianceQuery} />}
        {complianceQuery.isError && complianceQuery.data === undefined ? null : complianceQuery.isLoading ? (
          <div className="flex items-center gap-2 px-6 py-6 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin" aria-hidden="true" />
            {t("storageNetwork.compliance.loading")}
          </div>
        ) : !summary || summary.items.length === 0 ? (
          <EmptyState
            icon={CheckCircle2}
            title={t("storageNetwork.compliance.emptyTitle")}
            description={t("storageNetwork.compliance.emptyDescription")}
          />
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="pl-6">{t("storageNetwork.compliance.colVm")}</TableHead>
                <TableHead>{t("storageNetwork.compliance.colPool")}</TableHead>
                <TableHead>{t("storageNetwork.compliance.colPolicy")}</TableHead>
                <TableHead>{t("storageNetwork.compliance.colStatus")}</TableHead>
                <TableHead className="pr-6">{t("storageNetwork.compliance.colDetails")}</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {summary.items.map((item) => (
                <TableRow key={item.disk_id}>
                  <TableCell className="pl-6 font-medium">{item.vm_name}</TableCell>
                  <TableCell className="text-xs text-muted-foreground">
                    {item.pool_name} ({item.pool_type})
                  </TableCell>
                  <TableCell className="text-xs">{item.policy_name}</TableCell>
                  <TableCell>
                    <Badge variant={item.compliant ? "secondary" : "destructive"}>
                      {item.compliant
                        ? t("storageNetwork.compliance.statusCompliant")
                        : t("storageNetwork.compliance.statusDrifted")}
                    </Badge>
                  </TableCell>
                  <TableCell className="pr-6 text-xs text-muted-foreground">
                    {item.compliant ? t("storageNetwork.compliance.matchesDetails") : item.reasons.join("; ")}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </CardContent>
    </Card>
  );
}
