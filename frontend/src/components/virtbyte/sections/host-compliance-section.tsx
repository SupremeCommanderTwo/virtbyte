"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import { AlertTriangle, CheckCircle2, Loader2, Play, RefreshCw, ShieldCheck } from "lucide-react";
import type { HostRemediationRunView } from "@/api/types";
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
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useToast } from "@/hooks/use-toast";
import { useClusters } from "@/queries/clusters";
import {
  useClusterComplianceScan,
  useHostComplianceProfile,
  useRemediateCluster,
  useRemediationRuns,
  useUpdateHostComplianceProfile,
} from "@/queries/host-compliance";
import { QueryErrorState } from "@/components/virtbyte/query-error-state";
import { EmptyState } from "../empty-state";
import { CheckboxRow, Field } from "../form-bits";
import { useI18n } from "../i18n-provider";
import { SectionHeader } from "../section-header";
import { StatusBadge } from "../status-badge";

function splitCsv(text: string): string[] {
  return text
    .split(",")
    .map((part) => part.trim())
    .filter(Boolean);
}

export function HostComplianceSection() {
  const { t, formatAbsolute } = useI18n();
  const { toast } = useToast();
  const clustersQuery = useClusters();
  const clusters = React.useMemo(() => clustersQuery.data ?? [], [clustersQuery.data]);
  const [selectedClusterId, setSelectedClusterId] = React.useState("");
  const activeClusterId = selectedClusterId || clusters[0]?.id || "";

  const profileQuery = useHostComplianceProfile(activeClusterId);
  const scanQuery = useClusterComplianceScan(activeClusterId);
  const runsQuery = useRemediationRuns(activeClusterId);
  const updateProfile = useUpdateHostComplianceProfile(activeClusterId);
  const remediate = useRemediateCluster(activeClusterId);

  const [draft, setDraft] = React.useState<{
    clusterId: string;
    requireKvm: boolean;
    poolsText: string;
    networksText: string;
    capsText: string;
    maxSecPatches: string;
    autoEvacuate: boolean;
  } | null>(null);

  const [remediateOpen, setRemediateOpen] = React.useState(false);
  const [targetNodeIds, setTargetNodeIds] = React.useState<string[] | null>(null);
  const [patchStage, setPatchStage] = React.useState<"verify" | "stage" | "complete">("complete");
  const [rebootIfNeeded, setRebootIfNeeded] = React.useState(false);
  const [remediateReason, setRemediateReason] = React.useState(() => t("platformIdentity.compliance.defaultReason"));
  const [lastRun, setLastRun] = React.useState<HostRemediationRunView | null>(null);

  const serverProfile = profileQuery.data;
  const activeDraft = draft?.clusterId === activeClusterId ? draft : null;
  const requireKvm = activeDraft ? activeDraft.requireKvm : (serverProfile?.require_kvm ?? true);
  const poolsText = activeDraft ? activeDraft.poolsText : (serverProfile?.required_pools.join(", ") ?? "");
  const networksText = activeDraft ? activeDraft.networksText : (serverProfile?.required_networks.join(", ") ?? "");
  const capsText = activeDraft ? activeDraft.capsText : (serverProfile?.required_capabilities.join(", ") ?? "");
  const maxSecPatches = activeDraft
    ? activeDraft.maxSecPatches
    : String(serverProfile?.max_pending_security_patches ?? 0);
  const autoEvacuate = activeDraft ? activeDraft.autoEvacuate : (serverProfile?.auto_evacuate ?? true);

  const patchDraft = (
    changes: Partial<{
      requireKvm: boolean;
      poolsText: string;
      networksText: string;
      capsText: string;
      maxSecPatches: string;
      autoEvacuate: boolean;
    }>
  ) => {
    setDraft({
      clusterId: activeClusterId,
      requireKvm,
      poolsText,
      networksText,
      capsText,
      maxSecPatches,
      autoEvacuate,
      ...changes,
    });
  };

  const report = scanQuery.data ?? null;
  const driftedNodes = report?.nodes.filter((n) => !n.compliant) ?? [];
  const runs = runsQuery.data ?? [];

  const handleSaveProfile = (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeClusterId) return;
    const maxSec = Math.max(0, Number.parseInt(maxSecPatches || "0", 10) || 0);
    updateProfile.mutate(
      {
        require_kvm: requireKvm,
        required_pools: splitCsv(poolsText),
        required_networks: splitCsv(networksText),
        required_capabilities: splitCsv(capsText),
        max_pending_security_patches: maxSec,
        auto_evacuate: autoEvacuate,
      },
      {
        onSuccess: () => {
          setDraft(null);
          toast({ title: t("platformIdentity.compliance.toastBaselineSaved") });
        },
        onError: (err) =>
          toast({
            variant: "destructive",
            title: t("platformIdentity.compliance.toastSaveFailed"),
            description: err instanceof Error ? err.message : t("platformIdentity.compliance.toastSaveFailedDesc"),
          }),
      }
    );
  };

  const openRemediationModal = (nodeIds: string[] | null) => {
    setTargetNodeIds(nodeIds);
    setRemediateOpen(true);
  };

  const handleRemediate = (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeClusterId) return;
    remediate.mutate(
      {
        reason: remediateReason.trim() || t("platformIdentity.compliance.defaultReason"),
        stage: patchStage,
        reboot_if_needed: rebootIfNeeded,
        timeout_seconds: 60,
        node_ids: targetNodeIds,
      },
      {
        onSuccess: (run) => {
          setLastRun(run);
          setRemediateOpen(false);
          toast({
            title: t("platformIdentity.compliance.toastRemediationTitle", { status: run.status.toLowerCase() }),
            description: t("platformIdentity.compliance.toastRemediationDesc", {
              remediated: run.nodes_remediated,
              failed: run.nodes_failed,
              total: run.nodes_total,
            }),
          });
        },
        onError: (err) =>
          toast({
            variant: "destructive",
            title: t("platformIdentity.compliance.toastRemediationErrorTitle"),
            description:
              err instanceof Error ? err.message : t("platformIdentity.compliance.toastRemediationErrorDesc"),
          }),
      }
    );
  };

  if (clusters.length === 0 && !clustersQuery.isPending) {
    return (
      <div className="space-y-6">
        <SectionHeader
          eyebrow={t("sections.eyebrows.platform")}
          title={t("nav.sections.host-compliance")}
          description={t("sections.descriptions.host-compliance")}
        />
        {clustersQuery.isError ? <QueryErrorState query={clustersQuery} /> : <EmptyState
          icon={ShieldCheck}
          title={t("platformIdentity.compliance.emptyClustersTitle")}
          description={t("platformIdentity.compliance.emptyClustersDesc")}
        />}
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.platform")}
        title={t("nav.sections.host-compliance")}
        description={t("sections.descriptions.host-compliance")}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <ResourceSelect
              value={activeClusterId}
              onValueChange={setSelectedClusterId}
              className="w-[210px]"
              aria-label={t("platformIdentity.compliance.selectClusterAria")}
              placeholder={t("platformIdentity.compliance.chooseCluster")}
              options={clusters.map((cluster) => ({ value: cluster.id, label: cluster.name }))}
            />
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={!activeClusterId || scanQuery.isFetching}
              onClick={() => void scanQuery.refetch()}
            >
              <RefreshCw className={`size-3.5 ${scanQuery.isFetching ? "animate-spin" : ""}`} aria-hidden="true" />
              {t("platformIdentity.compliance.scanCluster")}
            </Button>
            <Button
              type="button"
              size="sm"
              disabled={!activeClusterId || driftedNodes.length === 0 || remediate.isPending}
              onClick={() => openRemediationModal(null)}
            >
              <Play className="size-3.5" aria-hidden="true" />
              {t("platformIdentity.compliance.rollingRemediate", { count: driftedNodes.length })}
            </Button>
          </div>
        }
      />

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>{t("platformIdentity.compliance.compliantHosts")}</CardDescription>
            <CardTitle className="flex items-center gap-2 text-2xl tabular-nums">
              <CheckCircle2 className="size-5 text-status-good" aria-hidden="true" />
              {report ? report.compliant_count : "—"}
            </CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>{t("platformIdentity.compliance.driftedHosts")}</CardDescription>
            <CardTitle className="flex items-center gap-2 text-2xl tabular-nums">
              <AlertTriangle
                className={`size-5 ${driftedNodes.length > 0 ? "text-status-warning" : "text-muted-foreground"}`}
                aria-hidden="true"
              />
              {report ? report.drifted_count : "—"}
            </CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>{t("platformIdentity.compliance.maxPendingPatches")}</CardDescription>
            <CardTitle className="text-2xl tabular-nums">{profileQuery.data?.max_pending_security_patches ?? 0}</CardTitle>
          </CardHeader>
        </Card>
        <Card>
          <CardHeader className="pb-2">
            <CardDescription>{t("platformIdentity.compliance.rollingAutoEvacuation")}</CardDescription>
            <CardTitle className="text-2xl">
              {profileQuery.data?.auto_evacuate ? t("common.enabled") : t("platformIdentity.compliance.manual")}
            </CardTitle>
          </CardHeader>
        </Card>
      </div>

      <div className="grid gap-6 lg:grid-cols-12">
        <Card className="lg:col-span-5">
          <CardHeader>
            <CardTitle className="text-base">{t("platformIdentity.compliance.baselineTitle")}</CardTitle>
            <CardDescription>{t("platformIdentity.compliance.baselineDesc")}</CardDescription>
          </CardHeader>
          <CardContent>
            <form className="space-y-4" onSubmit={handleSaveProfile}>
              <CheckboxRow
                id="cmp-kvm"
                checked={requireKvm}
                onCheckedChange={(checked) => patchDraft({ requireKvm: checked })}
                label={t("platformIdentity.compliance.requireKvmLabel")}
              />
              <CheckboxRow
                id="cmp-evac"
                checked={autoEvacuate}
                onCheckedChange={(checked) => patchDraft({ autoEvacuate: checked })}
                label={t("platformIdentity.compliance.autoEvacuateLabel")}
              />
              <Field label={t("platformIdentity.compliance.requiredPoolsLabel")} htmlFor="cmp-pools">
                <Input
                  id="cmp-pools"
                  value={poolsText}
                  placeholder={t("platformIdentity.compliance.requiredPoolsPlaceholder")}
                  onChange={(e) => patchDraft({ poolsText: e.target.value })}
                />
              </Field>
              <Field label={t("platformIdentity.compliance.requiredNetworksLabel")} htmlFor="cmp-nets">
                <Input
                  id="cmp-nets"
                  value={networksText}
                  placeholder={t("platformIdentity.compliance.requiredNetworksPlaceholder")}
                  onChange={(e) => patchDraft({ networksText: e.target.value })}
                />
              </Field>
              <Field label={t("platformIdentity.compliance.requiredCapsLabel")} htmlFor="cmp-caps">
                <Input
                  id="cmp-caps"
                  value={capsText}
                  placeholder={t("platformIdentity.compliance.requiredCapsPlaceholder")}
                  onChange={(e) => patchDraft({ capsText: e.target.value })}
                />
              </Field>
              <Field label={t("platformIdentity.compliance.maxPatchesLabel")} htmlFor="cmp-patches">
                <Input
                  id="cmp-patches"
                  type="number"
                  min={0}
                  max={1000}
                  value={maxSecPatches}
                  onChange={(e) => patchDraft({ maxSecPatches: e.target.value })}
                />
              </Field>
              <Button type="submit" size="sm" disabled={!activeClusterId || updateProfile.isPending}>
                {updateProfile.isPending ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : null}
                {t("platformIdentity.compliance.saveBaselineProfile")}
              </Button>
            </form>
          </CardContent>
        </Card>

        <Card className="lg:col-span-7">
          <CardHeader>
            <CardTitle className="text-base">{t("platformIdentity.compliance.driftMatrixTitle")}</CardTitle>
            <CardDescription>{t("platformIdentity.compliance.driftMatrixDesc")}</CardDescription>
          </CardHeader>
          <CardContent>
            {scanQuery.isError && <QueryErrorState query={scanQuery} />}
            {scanQuery.isError && scanQuery.data === undefined ? null : scanQuery.isPending ? (
              <p className="py-6 text-sm text-muted-foreground">{t("platformIdentity.compliance.scanningNodes")}</p>
            ) : (report?.nodes ?? []).length === 0 ? (
              <p className="py-6 text-sm text-muted-foreground">{t("platformIdentity.compliance.noNodesInCluster")}</p>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>{t("platformIdentity.compliance.colHost")}</TableHead>
                    <TableHead>{t("platformIdentity.compliance.colState")}</TableHead>
                    <TableHead>{t("platformIdentity.compliance.colCompliance")}</TableHead>
                    <TableHead>{t("platformIdentity.compliance.colDriftReasons")}</TableHead>
                    <TableHead className="text-right">{t("platformIdentity.compliance.colAction")}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {(report?.nodes ?? []).map((node) => (
                    <TableRow key={node.node_id}>
                      <TableCell className="font-medium">
                        <div>{node.node_name}</div>
                        <div className="text-xs text-muted-foreground">
                          {t("platformIdentity.compliance.hostSubline", {
                            mode: node.maintenance
                              ? t("status.maintenance")
                              : t("platformIdentity.compliance.inService"),
                            patches: node.pending_security_patches,
                          })}
                        </div>
                      </TableCell>
                      <TableCell>
                        <StatusBadge status={node.status} />
                      </TableCell>
                      <TableCell>
                        {node.compliant ? (
                          <Badge variant="secondary">{t("platformIdentity.compliance.compliant")}</Badge>
                        ) : (
                          <Badge variant="destructive">{t("platformIdentity.compliance.drifted")}</Badge>
                        )}
                      </TableCell>
                      <TableCell className="max-w-[260px]">
                        {node.drift_reasons.length === 0 ? (
                          <span className="text-xs text-muted-foreground">
                            {t("platformIdentity.compliance.matchesBaseline")}
                          </span>
                        ) : (
                          <ul className="list-disc space-y-0.5 pl-4 text-xs text-muted-foreground">
                            {node.drift_reasons.map((reason) => (
                              <li key={reason}>{reason}</li>
                            ))}
                          </ul>
                        )}
                      </TableCell>
                      <TableCell className="text-right">
                        {!node.compliant ? (
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            disabled={remediate.isPending}
                            onClick={() => openRemediationModal([node.node_id])}
                          >
                            {t("platformIdentity.compliance.remediate")}
                          </Button>
                        ) : null}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </CardContent>
        </Card>
      </div>

      {lastRun ? (
        <Card className="border-primary/30 bg-primary/5">
          <CardHeader className="pb-2">
            <CardTitle className="flex items-center gap-2 text-base">
              {t("platformIdentity.compliance.latestSweepTitle")} <StatusBadge status={lastRun.status} />
            </CardTitle>
            <CardDescription>
              {t("platformIdentity.compliance.latestSweepDesc", {
                remediated: lastRun.nodes_remediated,
                failed: lastRun.nodes_failed,
                total: lastRun.nodes_total,
              })}
            </CardDescription>
          </CardHeader>
          <CardContent className="space-y-2">
            {lastRun.results.map((item) => (
              <div key={item.node_id} className="flex flex-wrap items-center justify-between gap-2 rounded-md border bg-card px-3 py-2 text-xs">
                <span className="font-medium">{item.node_name}</span>
                <span className="text-muted-foreground">{item.detail}</span>
                <div className="flex items-center gap-2">
                  <Badge variant="outline">
                    {t("platformIdentity.compliance.evacuatedBadge", { count: item.evacuated_vms })}
                  </Badge>
                  <Badge variant="secondary">{item.outcome}</Badge>
                </div>
              </div>
            ))}
          </CardContent>
        </Card>
      ) : null}

      <Card>
        <CardHeader>
          <CardTitle className="text-base">{t("platformIdentity.compliance.historyTitle")}</CardTitle>
          <CardDescription>{t("platformIdentity.compliance.historyDesc")}</CardDescription>
        </CardHeader>
        <CardContent>
          {runs.length === 0 ? (
            <p className="text-sm text-muted-foreground">{t("platformIdentity.compliance.noRunsRecorded")}</p>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>{t("platformIdentity.compliance.colWhen")}</TableHead>
                  <TableHead>{t("platformIdentity.compliance.colActor")}</TableHead>
                  <TableHead>{t("platformIdentity.compliance.colOutcome")}</TableHead>
                  <TableHead>{t("platformIdentity.compliance.colNodes")}</TableHead>
                  <TableHead>{t("platformIdentity.compliance.colDetails")}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {runs.map((run) => (
                  <TableRow key={run.id}>
                    <TableCell className="text-xs text-muted-foreground">{formatAbsolute(run.created_at)}</TableCell>
                    <TableCell className="text-xs">{run.actor}</TableCell>
                    <TableCell>
                      <StatusBadge status={run.status} />
                    </TableCell>
                    <TableCell className="text-xs tabular-nums">
                      {t("platformIdentity.compliance.runNodesSummary", {
                        remediated: run.nodes_remediated,
                        total: run.nodes_total,
                        failed: run.nodes_failed,
                      })}
                    </TableCell>
                    <TableCell className="text-xs text-muted-foreground">
                      {run.results.map((r) => `${r.node_name}: ${r.outcome}`).join(" · ")}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      <Dialog open={remediateOpen} onOpenChange={setRemediateOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t("platformIdentity.compliance.dialogTitle")}</DialogTitle>
            <DialogDescription>{t("platformIdentity.compliance.dialogDesc")}</DialogDescription>
          </DialogHeader>
          <form className="space-y-4" onSubmit={handleRemediate}>
            <Field label={t("platformIdentity.compliance.stageLabel")} htmlFor="rem-stage">
              <Select value={patchStage} onValueChange={(v) => setPatchStage(v as "verify" | "stage" | "complete")}>
                <SelectTrigger id="rem-stage">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="verify">{t("platformIdentity.compliance.stageVerify")}</SelectItem>
                  <SelectItem value="stage">{t("platformIdentity.compliance.stageStage")}</SelectItem>
                  <SelectItem value="complete">{t("platformIdentity.compliance.stageComplete")}</SelectItem>
                </SelectContent>
              </Select>
            </Field>
            <Field label={t("platformIdentity.compliance.auditReasonLabel")} htmlFor="rem-reason">
              <Input
                id="rem-reason"
                value={remediateReason}
                maxLength={256}
                onChange={(e) => setRemediateReason(e.target.value)}
              />
            </Field>
            <CheckboxRow
              id="rem-reboot"
              checked={rebootIfNeeded}
              onCheckedChange={setRebootIfNeeded}
              label={t("platformIdentity.compliance.allowRebootLabel")}
            />
            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setRemediateOpen(false)}>
                {t("common.cancel")}
              </Button>
              <Button type="submit" disabled={remediate.isPending}>
                {remediate.isPending ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : null}
                {t("platformIdentity.compliance.runRemediation")}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  );
}
