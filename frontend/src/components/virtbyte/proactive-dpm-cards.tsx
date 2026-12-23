"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import { Activity, HeartPulse, Power, RefreshCw, Zap } from "lucide-react";
import type { NodeSummary } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useToast } from "@/hooks/use-toast";
import {
  useApplyDpmRecommendation,
  useDismissDpmRecommendation,
  useDpmHosts,
  useDpmRecommendations,
  useEvaluateDpm,
  useProactiveHealthEvents,
  useReportHealthSignal,
} from "@/queries/proactive-dpm";
import { Field } from "./form-bits";
import { useI18n } from "./i18n-provider";
import { StatusBadge } from "./status-badge";

type SignalSource = "agent_smart" | "agent_memory" | "host_error" | "manual";
type SignalSeverity = "warning" | "critical";

export function ProactiveDpmCards({ clusterId, nodes }: { clusterId: string; nodes: NodeSummary[] }) {
  const { t, formatAbsolute } = useI18n();
  const { toast } = useToast();
  const eventsQuery = useProactiveHealthEvents(clusterId);
  const dpmHostsQuery = useDpmHosts(clusterId);
  const dpmRecsQuery = useDpmRecommendations(clusterId);

  const reportSignal = useReportHealthSignal(clusterId);
  const evaluateDpm = useEvaluateDpm(clusterId);
  const applyDpm = useApplyDpmRecommendation(clusterId);
  const dismissDpm = useDismissDpmRecommendation(clusterId);

  const [nodeId, setNodeId] = React.useState("");
  const targetNodeId = nodeId || nodes[0]?.id || "";
  const [source, setSource] = React.useState<SignalSource>("agent_smart");
  const [severity, setSeverity] = React.useState<SignalSeverity>("critical");
  const [summary, setSummary] = React.useState(() => t("platformIdentity.proactiveDpm.defaultSummary"));

  const handleReportSignal = (e: React.FormEvent) => {
    e.preventDefault();
    if (!targetNodeId || !summary.trim()) return;
    reportSignal.mutate(
      {
        node_id: targetNodeId,
        signal_source: source,
        severity,
        summary: summary.trim(),
      },
      {
        onSuccess: (ev) =>
          toast({
            title: t("platformIdentity.proactiveDpm.toastSignalTitle", { action: ev.action_taken }),
            description: t("platformIdentity.proactiveDpm.toastSignalDesc", {
              node: ev.node_name,
              count: ev.evacuated_vms,
            }),
          }),
        onError: (err) =>
          toast({
            variant: "destructive",
            title: t("platformIdentity.proactiveDpm.toastSignalErrorTitle"),
            description:
              err instanceof Error ? err.message : t("platformIdentity.proactiveDpm.toastSignalErrorDesc"),
          }),
      }
    );
  };

  return (
    <div className="grid gap-6 lg:grid-cols-2">
      <Card>
        <CardHeader className="border-b pb-4">
          <CardTitle className="flex items-center gap-2 text-base">
            <HeartPulse className="size-4 text-primary" aria-hidden="true" />
            {t("platformIdentity.proactiveDpm.phaTitle")}
          </CardTitle>
          <CardDescription>{t("platformIdentity.proactiveDpm.phaDesc")}</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4 pt-4">
          <form className="space-y-3 rounded-lg border bg-muted/20 p-3" onSubmit={handleReportSignal}>
            <p className="text-xs font-medium text-muted-foreground">
              {t("platformIdentity.proactiveDpm.ingestSignalHeading")}
            </p>
            <div className="grid gap-2 sm:grid-cols-3">
              <Field label={t("platformIdentity.proactiveDpm.targetHost")} htmlFor="pha-node">
                <ResourceSelect
                  value={targetNodeId}
                  onValueChange={setNodeId}
                  id="pha-node"
                  placeholder={t("platformIdentity.proactiveDpm.chooseHost")}
                  title={t("platformIdentity.proactiveDpm.targetHost")}
                  options={nodes.map((node) => ({
                    value: node.id,
                    label: node.name,
                    filters: { [t("common.status")]: node.status, [t("nav.sections.clusters")]: node.cluster_name },
                    keywords: [node.hostname ?? ""],
                  }))}
                />
              </Field>
              <Field label={t("platformIdentity.proactiveDpm.signalSource")} htmlFor="pha-src">
                <Select value={source} onValueChange={(v) => setSource(v as SignalSource)}>
                  <SelectTrigger id="pha-src">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="agent_smart">{t("platformIdentity.proactiveDpm.sourceSmart")}</SelectItem>
                    <SelectItem value="agent_memory">{t("platformIdentity.proactiveDpm.sourceMemory")}</SelectItem>
                    <SelectItem value="host_error">{t("platformIdentity.proactiveDpm.sourceHostError")}</SelectItem>
                    <SelectItem value="manual">{t("platformIdentity.proactiveDpm.sourceManual")}</SelectItem>
                  </SelectContent>
                </Select>
              </Field>
              <Field label={t("platformIdentity.proactiveDpm.severity")} htmlFor="pha-sev">
                <Select value={severity} onValueChange={(v) => setSeverity(v as SignalSeverity)}>
                  <SelectTrigger id="pha-sev">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="warning">{t("platformIdentity.proactiveDpm.severityWarning")}</SelectItem>
                    <SelectItem value="critical">{t("platformIdentity.proactiveDpm.severityCritical")}</SelectItem>
                  </SelectContent>
                </Select>
              </Field>
            </div>
            <div className="flex gap-2">
              <Input
                value={summary}
                maxLength={256}
                placeholder={t("platformIdentity.proactiveDpm.detailPlaceholder")}
                onChange={(e) => setSummary(e.target.value)}
              />
              <Button type="submit" size="sm" disabled={!targetNodeId || reportSignal.isPending}>
                {t("platformIdentity.proactiveDpm.report")}
              </Button>
            </div>
          </form>

          {(eventsQuery.data ?? []).length === 0 ? (
            <p className="text-xs text-muted-foreground">{t("platformIdentity.proactiveDpm.noPhaEvents")}</p>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>{t("platformIdentity.proactiveDpm.colHost")}</TableHead>
                  <TableHead>{t("platformIdentity.proactiveDpm.colSignal")}</TableHead>
                  <TableHead>{t("platformIdentity.proactiveDpm.colAction")}</TableHead>
                  <TableHead>{t("platformIdentity.proactiveDpm.colDetail")}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {(eventsQuery.data ?? []).slice(0, 6).map((ev) => (
                  <TableRow key={ev.id}>
                    <TableCell className="text-xs font-medium">{ev.node_name}</TableCell>
                    <TableCell className="text-xs">
                      <Badge variant={ev.severity === "critical" ? "destructive" : "secondary"}>
                        {ev.severity}
                      </Badge>
                    </TableCell>
                    <TableCell className="text-xs">
                      <Badge variant="outline">{ev.action_taken}</Badge>
                      {ev.evacuated_vms > 0
                        ? ` ${t("platformIdentity.proactiveDpm.evacuatedVmsSuffix", { count: ev.evacuated_vms })}`
                        : ""}
                    </TableCell>
                    <TableCell className="max-w-[180px] truncate text-xs text-muted-foreground">{ev.summary}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="flex flex-row flex-wrap items-start justify-between gap-2 border-b pb-4">
          <div>
            <CardTitle className="flex items-center gap-2 text-base">
              <Zap className="size-4 text-primary" aria-hidden="true" />
              {t("platformIdentity.proactiveDpm.dpmTitle")}
            </CardTitle>
            <CardDescription>{t("platformIdentity.proactiveDpm.dpmDesc")}</CardDescription>
          </div>
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={evaluateDpm.isPending}
            onClick={() =>
              evaluateDpm.mutate(undefined, {
                onSuccess: (res) =>
                  toast({
                    title: t("platformIdentity.proactiveDpm.toastDpmEvalTitle", { load: res.cluster_load_percent }),
                    description: t("platformIdentity.proactiveDpm.toastDpmEvalDesc", {
                      count: res.recommendations.length,
                    }),
                  }),
              })
            }
          >
            <RefreshCw className={`size-3.5 ${evaluateDpm.isPending ? "animate-spin" : ""}`} aria-hidden="true" />
            {t("platformIdentity.proactiveDpm.evaluateDpm")}
          </Button>
        </CardHeader>
        <CardContent className="space-y-4 pt-4">
          <div className="space-y-2">
            <p className="text-xs font-medium text-muted-foreground">
              {t("platformIdentity.proactiveDpm.hostPowerStates")}
            </p>
            <div className="flex flex-wrap gap-2">
              {(dpmHostsQuery.data ?? []).map((host) => (
                <div key={host.node_id} className="flex items-center gap-2 rounded-md border px-2.5 py-1.5 text-xs">
                  <Power
                    className={`size-3.5 ${host.power_state === "active" ? "text-status-good" : "text-status-warning"}`}
                    aria-hidden="true"
                  />
                  <span className="font-medium">{host.node_name}</span>
                  <Badge variant={host.power_state === "active" ? "secondary" : "outline"}>{host.power_state}</Badge>
                </div>
              ))}
            </div>
          </div>

          {(dpmRecsQuery.data ?? []).length === 0 ? (
            <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
              <Activity className="size-3.5" aria-hidden="true" />
              {t("platformIdentity.proactiveDpm.dpmBalanced")}
            </p>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>{t("platformIdentity.proactiveDpm.colHost")}</TableHead>
                  <TableHead>{t("platformIdentity.proactiveDpm.colRecommendation")}</TableHead>
                  <TableHead>{t("common.status")}</TableHead>
                  <TableHead className="text-right">{t("platformIdentity.proactiveDpm.colAction")}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {(dpmRecsQuery.data ?? []).slice(0, 6).map((rec) => (
                  <TableRow key={rec.id}>
                    <TableCell className="text-xs font-medium">
                      <div>{rec.node_name}</div>
                      <div className="text-[11px] text-muted-foreground">
                        {t("platformIdentity.proactiveDpm.loadPct", { load: rec.cluster_load_percent })}
                      </div>
                    </TableCell>
                    <TableCell className="max-w-[200px] text-xs">
                      <Badge variant="outline">{rec.action}</Badge>
                      <p className="mt-0.5 truncate text-[11px] text-muted-foreground" title={rec.reason}>
                        {rec.reason}
                      </p>
                    </TableCell>
                    <TableCell className="text-xs">
                      <StatusBadge status={rec.status} />
                      {rec.applied_at ? (
                        <div className="text-[10px] text-muted-foreground">{formatAbsolute(rec.applied_at)}</div>
                      ) : null}
                    </TableCell>
                    <TableCell className="text-right">
                      {rec.status === "PENDING" ? (
                        <div className="inline-flex gap-1">
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            disabled={applyDpm.isPending}
                            onClick={() =>
                              applyDpm.mutate(rec.id, {
                                onSuccess: (applied) =>
                                  toast({
                                    title: t("platformIdentity.proactiveDpm.toastDpmAppliedTitle", {
                                      action: applied.action,
                                    }),
                                    description: applied.node_name,
                                  }),
                              })
                            }
                          >
                            {t("platformIdentity.proactiveDpm.apply")}
                          </Button>
                          <Button
                            type="button"
                            size="sm"
                            variant="ghost"
                            disabled={dismissDpm.isPending}
                            onClick={() => dismissDpm.mutate(rec.id)}
                          >
                            {t("platformIdentity.proactiveDpm.dismiss")}
                          </Button>
                        </div>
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
  );
}
