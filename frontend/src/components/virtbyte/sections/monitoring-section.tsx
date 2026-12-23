"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import { Activity, Bell, Clock, Copy, Cpu, KeyRound, Play, Plus, Sliders, Trash2 } from "lucide-react";
import { Area, AreaChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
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
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useToast } from "@/hooks/use-toast";
import { useManagedVms } from "@/queries/compute";
import { useNodes } from "@/queries/nodes";
import {
  useAlarmEvents,
  useAlarmRules,
  useApiTokens,
  useCapacityForecast,
  useCreateAlarmRule,
  useCreateApiToken,
  useCreateResourceProfile,
  useCreateScheduledTask,
  useDeleteAlarmRule,
  useDeleteScheduledTask,
  useMetricHistory,
  useResourceProfiles,
  useRevokeApiToken,
  useRunScheduledTask,
  useScheduledTasks,
  useTestAlarmRule,
} from "@/queries/operations-ha";
import { EmptyState } from "../empty-state";
import { Field } from "../form-bits";
import { useI18n } from "../i18n-provider";
import { SectionHeader } from "../section-header";
import { StatCard } from "../stat-card";
import { StatusBadge } from "../status-badge";

export function MonitoringSection({ projectId, admin }: { projectId: string; admin: boolean }) {
  const { t, locale, formatBytes } = useI18n();
  const { toast } = useToast();
  const vmsQuery = useManagedVms(projectId);
  const nodesQuery = useNodes(undefined, { enabled: admin });
  const vms = vmsQuery.data ?? [];
  const nodes = nodesQuery.data ?? [];

  const [targetKind, setTargetKind] = React.useState<"vm" | "node">("vm");
  const [selectedVmId, setSelectedVmId] = React.useState("");
  const [selectedNodeId, setSelectedNodeId] = React.useState("");
  const effectiveKind = admin ? targetKind : "vm";
  const targetId = effectiveKind === "node" ? selectedNodeId || nodes[0]?.id || "" : selectedVmId || vms[0]?.id || "";

  const metricsQuery = useMetricHistory(effectiveKind, targetId);
  const alarmsQuery = useAlarmRules();
  const eventsQuery = useAlarmEvents();
  const capacityQuery = useCapacityForecast({ enabled: admin });

  const createAlarm = useCreateAlarmRule();
  const deleteAlarm = useDeleteAlarmRule();
  const testAlarm = useTestAlarmRule();
  const [ruleOpen, setRuleOpen] = React.useState(false);
  const [eventsOpen, setEventsOpen] = React.useState(false);
  const [ruleName, setRuleName] = React.useState("high-cpu-alert");
  const [ruleTargetKind, setRuleTargetKind] = React.useState<"node" | "vm">("node");
  const [ruleMetric, setRuleMetric] = React.useState<"cpu_percent" | "memory_percent" | "disk_bytes" | "net_bytes">("cpu_percent");
  const [ruleOperator, setRuleOperator] = React.useState<"gt" | "gte" | "lt" | "lte">("gte");
  const [threshold, setThreshold] = React.useState("85");
  const [webhookUrl, setWebhookUrl] = React.useState("");
  const [webhookSecret, setWebhookSecret] = React.useState("");
  const [cooldownSeconds, setCooldownSeconds] = React.useState("0");
  const [notifyEmail, setNotifyEmail] = React.useState("ops@example.org");

  const samples = metricsQuery.data ?? [];
  const latestSample = samples.length > 0 ? samples[samples.length - 1] : null;
  const chartData = samples.map((pt) => ({
    time: new Date(pt.sampled_at_unix_ms).toLocaleTimeString(locale),
    cpu: Number(pt.cpu_percent.toFixed(1)),
    memory: pt.memory_total_bytes > 0 ? Number(((pt.memory_used_bytes / pt.memory_total_bytes) * 100).toFixed(1)) : 0,
    diskMb: Number(((pt.disk_read_bytes + pt.disk_write_bytes) / (1024 * 1024)).toFixed(2)),
    netMb: Number(((pt.net_rx_bytes + pt.net_tx_bytes) / (1024 * 1024)).toFixed(2)),
  }));
  const rules = alarmsQuery.data ?? [];
  const firedEvents = eventsQuery.data ?? [];

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.operations")}
        title={t("nav.sections.monitoring")}
        description={t("sections.descriptions.monitoring")}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="outline" onClick={() => setEventsOpen(true)}>
              {t("opsSecurity.monitoring.firedEventsBtn", { count: firedEvents.length })}
            </Button>
            {admin ? (
              <Button onClick={() => setRuleOpen(true)} className="gap-1.5">
                <Plus className="size-4" aria-hidden="true" />
                {t("opsSecurity.monitoring.newAlarmRule")}
              </Button>
            ) : null}
          </div>
        }
      />

      {admin && capacityQuery.data ? (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <StatCard
            label={t("opsSecurity.monitoring.clusterSaturation")}
            value={capacityQuery.data.saturation_status}
            icon={Activity}
          />
          <StatCard
            label={t("opsSecurity.monitoring.vcpuReservation")}
            value={`${capacityQuery.data.reserved_vcpus} / ${capacityQuery.data.total_cpus}`}
            icon={Cpu}
          />
          <StatCard
            label={t("opsSecurity.monitoring.memoryReserved")}
            value={`${formatBytes(capacityQuery.data.reserved_memory_bytes)} / ${formatBytes(capacityQuery.data.total_memory_bytes)}`}
            icon={Activity}
          />
          <StatCard
            label={t("opsSecurity.monitoring.headroomSmallVms")}
            value={String(capacityQuery.data.estimated_remaining_small_vms)}
            icon={Cpu}
          />
        </div>
      ) : null}

      <Card>
        <CardHeader className="flex flex-col gap-3 border-b pb-4 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <CardTitle>{t("opsSecurity.monitoring.telemetryTitle")}</CardTitle>
            <CardDescription>{t("opsSecurity.monitoring.telemetryDesc")}</CardDescription>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {admin ? (
              <Select value={effectiveKind} onValueChange={(v) => setTargetKind(v as "vm" | "node")}>
                <SelectTrigger className="w-32">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="vm">{t("opsSecurity.monitoring.kindVm")}</SelectItem>
                  <SelectItem value="node">{t("opsSecurity.monitoring.kindNode")}</SelectItem>
                </SelectContent>
              </Select>
            ) : null}
            {effectiveKind === "vm" && vms.length > 0 ? (
              <ResourceSelect
                value={targetId}
                onValueChange={setSelectedVmId}
                className="w-56"
                placeholder={t("opsSecurity.monitoring.chooseVm")}
                options={vms.map((vm) => ({
                  value: vm.id,
                  label: vm.display_name,
                  filters: { [t("workloads.colNode")]: vm.node_name, [t("common.status")]: vm.observed_state ?? t("common.unknown") },
                  keywords: [vm.libvirt_uuid, vm.name],
                }))}
              />
            ) : null}
            {effectiveKind === "node" && nodes.length > 0 ? (
              <ResourceSelect
                value={targetId}
                onValueChange={setSelectedNodeId}
                className="w-56"
                placeholder={t("opsSecurity.monitoring.chooseNode")}
                options={nodes.map((node) => ({
                  value: node.id,
                  label: node.name,
                  filters: { [t("common.status")]: node.status, [t("nav.sections.clusters")]: node.cluster_name },
                  keywords: [node.hostname ?? ""],
                }))}
              />
            ) : null}
          </div>
        </CardHeader>
        <CardContent className="space-y-6 pt-5">
          {chartData.length === 0 ? (
            <p className="py-12 text-center text-sm text-muted-foreground">
              {effectiveKind === "vm"
                ? t("opsSecurity.monitoring.noSamplesVm")
                : t("opsSecurity.monitoring.noSamplesNode")}
            </p>
          ) : (
            <>
              {latestSample ? (
                <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
                  <div className="rounded-lg border p-3 text-xs">
                    <div className="text-muted-foreground">{t("opsSecurity.monitoring.latestCpu")}</div>
                    <div className="mt-1 text-base font-semibold">{latestSample.cpu_percent.toFixed(1)}%</div>
                  </div>
                  <div className="rounded-lg border p-3 text-xs">
                    <div className="text-muted-foreground">{t("opsSecurity.monitoring.memoryUsed")}</div>
                    <div className="mt-1 text-base font-semibold">
                      {formatBytes(latestSample.memory_used_bytes)} / {formatBytes(latestSample.memory_total_bytes)}
                    </div>
                  </div>
                  <div className="rounded-lg border p-3 text-xs">
                    <div className="text-muted-foreground">{t("opsSecurity.monitoring.diskIoRw")}</div>
                    <div className="mt-1 text-base font-semibold">
                      {formatBytes(latestSample.disk_read_bytes)} / {formatBytes(latestSample.disk_write_bytes)}
                    </div>
                  </div>
                  <div className="rounded-lg border p-3 text-xs">
                    <div className="text-muted-foreground">{t("opsSecurity.monitoring.networkIoRxTx")}</div>
                    <div className="mt-1 text-base font-semibold">
                      {formatBytes(latestSample.net_rx_bytes)} / {formatBytes(latestSample.net_tx_bytes)}
                    </div>
                  </div>
                </div>
              ) : null}

              <div className="grid gap-6 lg:grid-cols-2">
                <div className="space-y-2">
                  <p className="text-xs font-medium text-muted-foreground">
                    {t("opsSecurity.monitoring.cpuMemoryChartTitle")}
                  </p>
                  <div className="h-56 w-full">
                    <ResponsiveContainer width="100%" height="100%">
                      <AreaChart data={chartData}>
                        <CartesianGrid strokeDasharray="3 3" />
                        <XAxis dataKey="time" />
                        <YAxis domain={[0, 100]} />
                        <Tooltip />
                        <Area
                          type="monotone"
                          dataKey="cpu"
                          name={t("opsSecurity.monitoring.cpuSeriesName")}
                          stroke="hsl(var(--primary))"
                          fill="hsl(var(--primary) / 0.2)"
                        />
                        <Area
                          type="monotone"
                          dataKey="memory"
                          name={t("opsSecurity.monitoring.memorySeriesName")}
                          stroke="#10b981"
                          fill="#10b98133"
                        />
                      </AreaChart>
                    </ResponsiveContainer>
                  </div>
                </div>

                <div className="space-y-2">
                  <p className="text-xs font-medium text-muted-foreground">
                    {t("opsSecurity.monitoring.ioChartTitle")}
                  </p>
                  <div className="h-56 w-full">
                    <ResponsiveContainer width="100%" height="100%">
                      <AreaChart data={chartData}>
                        <CartesianGrid strokeDasharray="3 3" />
                        <XAxis dataKey="time" />
                        <YAxis />
                        <Tooltip />
                        <Area
                          type="monotone"
                          dataKey="diskMb"
                          name={t("opsSecurity.monitoring.diskIoSeriesName")}
                          stroke="#f59e0b"
                          fill="#f59e0b33"
                        />
                        <Area
                          type="monotone"
                          dataKey="netMb"
                          name={t("opsSecurity.monitoring.netIoSeriesName")}
                          stroke="#6366f1"
                          fill="#6366f133"
                        />
                      </AreaChart>
                    </ResponsiveContainer>
                  </div>
                </div>
              </div>
            </>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="border-b pb-4">
          <CardTitle className="flex items-center gap-2">
            <Bell className="size-4 text-primary" aria-hidden="true" />
            {t("opsSecurity.monitoring.alarmRulesTitle", { count: rules.length })}
          </CardTitle>
          <CardDescription>{t("opsSecurity.monitoring.alarmRulesDesc")}</CardDescription>
        </CardHeader>
        <CardContent className="p-0">
          {rules.length === 0 ? (
            <EmptyState
              icon={Bell}
              title={t("opsSecurity.monitoring.noRulesTitle")}
              description={t("opsSecurity.monitoring.noRulesDesc")}
            />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">{t("opsSecurity.monitoring.colRule")}</TableHead>
                  <TableHead>{t("opsSecurity.monitoring.colCondition")}</TableHead>
                  <TableHead>{t("opsSecurity.monitoring.colNotify")}</TableHead>
                  {admin ? <TableHead className="pr-6 text-right">{t("opsSecurity.monitoring.colAction")}</TableHead> : null}
                </TableRow>
              </TableHeader>
              <TableBody>
                {rules.map((rule) => (
                  <TableRow key={rule.id}>
                    <TableCell className="pl-6 font-medium">{rule.name}</TableCell>
                    <TableCell className="font-mono text-xs text-muted-foreground">
                      {rule.target_kind} {rule.metric} {rule.operator} {rule.threshold}
                    </TableCell>
                    <TableCell className="text-xs text-muted-foreground">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span>{[rule.notify_email, rule.webhook_url].filter(Boolean).join(" · ") || "—"}</span>
                        {rule.has_webhook_secret ? (
                          <Badge variant="secondary" className="text-[10px]">
                            {t("opsSecurity.monitoring.signedWebhookBadge")}
                          </Badge>
                        ) : null}
                      </div>
                    </TableCell>
                    {admin ? (
                      <TableCell className="pr-6 text-right">
                        <div className="flex justify-end gap-1">
                          <Button
                            size="sm"
                            variant="outline"
                            className="h-7 px-2 text-xs"
                            disabled={testAlarm.isPending}
                            onClick={() =>
                              testAlarm.mutate(rule.id, {
                                onSuccess: (res) =>
                                  toast({ title: t("opsSecurity.monitoring.testRuleSent", { status: res.notification_status }) }),
                                onError: (err) =>
                                  toast({
                                    variant: "destructive",
                                    title: t("opsSecurity.monitoring.failedToast"),
                                    description: err.message,
                                  }),
                              })
                            }
                          >
                            {t("opsSecurity.monitoring.testRuleBtn")}
                          </Button>
                          <Button
                            size="icon"
                            variant="ghost"
                            aria-label={t("opsSecurity.monitoring.deleteRuleAria", { name: rule.name })}
                            onClick={() => deleteAlarm.mutate(rule.id)}
                          >
                            <Trash2 className="size-3.5 text-destructive" aria-hidden="true" />
                          </Button>
                        </div>
                      </TableCell>
                    ) : null}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      <Sheet open={eventsOpen} onOpenChange={setEventsOpen}>
        <SheetContent side="right" className="w-full overflow-y-auto sm:max-w-lg">
          <SheetHeader>
            <SheetTitle>{t("opsSecurity.monitoring.firedEventsTitle", { count: firedEvents.length })}</SheetTitle>
            <SheetDescription>{t("opsSecurity.monitoring.firedEventsDesc")}</SheetDescription>
          </SheetHeader>
          <div className="p-0">
            {firedEvents.length === 0 ? (
              <EmptyState
                icon={Bell}
                title={t("opsSecurity.monitoring.noEventsTitle")}
                description={t("opsSecurity.monitoring.noEventsDesc")}
              />
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="pl-6">{t("opsSecurity.monitoring.colMessage")}</TableHead>
                    <TableHead>{t("opsSecurity.monitoring.colNotify")}</TableHead>
                    <TableHead className="pr-6 text-right">{t("opsSecurity.monitoring.colState")}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {firedEvents.slice(0, 20).map((ev) => (
                    <TableRow key={ev.id}>
                      <TableCell className="pl-6 text-xs">{ev.message}</TableCell>
                      <TableCell className="font-mono text-[11px] text-muted-foreground">{ev.notification_status}</TableCell>
                      <TableCell className="pr-6 text-right">
                        <StatusBadge status={ev.state === "FIRING" ? "failed" : "active"} />
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </div>
        </SheetContent>
      </Sheet>

      {admin ? (
        <Dialog open={ruleOpen} onOpenChange={setRuleOpen}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>{t("opsSecurity.monitoring.newAlarmRule")}</DialogTitle>
              <DialogDescription>{t("opsSecurity.monitoring.newRuleDesc")}</DialogDescription>
            </DialogHeader>
            <form
              className="space-y-4"
              onSubmit={(e) => {
                e.preventDefault();
                createAlarm.mutate(
                  {
                    name: ruleName,
                    target_kind: ruleTargetKind,
                    metric: ruleMetric,
                    operator: ruleOperator,
                    threshold: Number(threshold),
                    webhook_url: webhookUrl.trim() || null,
                    webhook_secret: webhookSecret.trim() || null,
                    notify_email: notifyEmail.trim() || null,
                    cooldown_seconds: Math.max(0, Number(cooldownSeconds) || 0),
                  },
                  {
                    onSuccess: () => {
                      toast({ title: t("opsSecurity.monitoring.ruleCreatedToast") });
                      setRuleOpen(false);
                    },
                    onError: (err) =>
                      toast({
                        variant: "destructive",
                        title: t("opsSecurity.monitoring.failedToast"),
                        description: err.message,
                      }),
                  }
                );
              }}
            >
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label={t("opsSecurity.monitoring.ruleNameLabel")} required>
                  <Input value={ruleName} onChange={(e) => setRuleName(e.target.value)} />
                </Field>
                <Field label={t("opsSecurity.monitoring.targetKindLabel")}>
                  <Select value={ruleTargetKind} onValueChange={(v) => setRuleTargetKind(v as "node" | "vm")}>
                    <SelectTrigger>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="node">{t("opsSecurity.monitoring.kindNode")}</SelectItem>
                      <SelectItem value="vm">{t("opsSecurity.monitoring.kindVm")}</SelectItem>
                    </SelectContent>
                  </Select>
                </Field>
              </div>
              <div className="grid gap-3 sm:grid-cols-3">
                <Field label={t("opsSecurity.monitoring.metricLabel")}>
                  <Select
                    value={ruleMetric}
                    onValueChange={(v) => setRuleMetric(v as "cpu_percent" | "memory_percent" | "disk_bytes" | "net_bytes")}
                  >
                    <SelectTrigger>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="cpu_percent">cpu_percent</SelectItem>
                      <SelectItem value="memory_percent">memory_percent</SelectItem>
                      <SelectItem value="disk_bytes">disk_bytes</SelectItem>
                      <SelectItem value="net_bytes">net_bytes</SelectItem>
                    </SelectContent>
                  </Select>
                </Field>
                <Field label={t("opsSecurity.monitoring.operatorLabel")}>
                  <Select value={ruleOperator} onValueChange={(v) => setRuleOperator(v as "gt" | "gte" | "lt" | "lte")}>
                    <SelectTrigger>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="gte">&gt;=</SelectItem>
                      <SelectItem value="gt">&gt;</SelectItem>
                      <SelectItem value="lte">&lt;=</SelectItem>
                      <SelectItem value="lt">&lt;</SelectItem>
                    </SelectContent>
                  </Select>
                </Field>
                <Field label={t("opsSecurity.monitoring.cpuThresholdLabel")} required>
                  <Input type="number" value={threshold} onChange={(e) => setThreshold(e.target.value)} />
                </Field>
              </div>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label={t("opsSecurity.monitoring.webhookUrlLabel")}>
                  <Input value={webhookUrl} onChange={(e) => setWebhookUrl(e.target.value)} placeholder="https://..." />
                </Field>
                <Field label={t("opsSecurity.monitoring.webhookSecretLabel")}>
                  <Input
                    type="password"
                    value={webhookSecret}
                    onChange={(e) => setWebhookSecret(e.target.value)}
                    placeholder="••••••"
                  />
                </Field>
              </div>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label={t("opsSecurity.monitoring.notifyEmailLabel")}>
                  <Input value={notifyEmail} onChange={(e) => setNotifyEmail(e.target.value)} />
                </Field>
                <Field label={t("opsSecurity.monitoring.cooldownLabel")}>
                  <Input type="number" min={0} value={cooldownSeconds} onChange={(e) => setCooldownSeconds(e.target.value)} />
                </Field>
              </div>
              <DialogFooter className="pt-2">
                <Button type="button" variant="outline" onClick={() => setRuleOpen(false)}>
                  {t("common.cancel")}
                </Button>
                <Button type="submit" disabled={createAlarm.isPending}>
                  {t("opsSecurity.monitoring.createRuleSubmit")}
                </Button>
              </DialogFooter>
            </form>
          </DialogContent>
        </Dialog>
      ) : null}
    </div>
  );
}

export function AutomationSection({ projectId, admin }: { projectId: string; admin: boolean }) {
  const { t } = useI18n();
  const { toast } = useToast();
  const vmsQuery = useManagedVms(projectId);
  const schedulesQuery = useScheduledTasks(projectId);
  const createSched = useCreateScheduledTask(projectId);
  const runSched = useRunScheduledTask(projectId);
  const delSched = useDeleteScheduledTask(projectId);

  const [createOpen, setCreateOpen] = React.useState(false);
  const [schedName, setSchedName] = React.useState("nightly-metering");
  const [schedAction, setSchedAction] = React.useState<"sample_usage" | "start" | "shutdown" | "snapshot" | "backup">(
    "sample_usage"
  );
  const [schedVmId, setSchedVmId] = React.useState("__none__");
  const [cronExpr, setCronExpr] = React.useState("0 2 * * *");
  const schedules = schedulesQuery.data ?? [];
  const vms = vmsQuery.data ?? [];

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.operations")}
        title={t("nav.sections.automation")}
        description={t("sections.descriptions.automation")}
        actions={
          admin ? (
            <Button onClick={() => setCreateOpen(true)} className="gap-1.5">
              <Plus className="size-4" aria-hidden="true" />
              {t("opsSecurity.automation.newSchedule")}
            </Button>
          ) : null
        }
      />

      <Card>
        <CardHeader className="border-b pb-4">
          <CardTitle className="flex items-center gap-2">
            <Clock className="size-4 text-primary" aria-hidden="true" />
            {t("opsSecurity.automation.cardTitle", { count: schedules.length })}
          </CardTitle>
        </CardHeader>
        <CardContent className="p-0">
          {schedules.length === 0 ? (
            <EmptyState
              icon={Clock}
              title={t("opsSecurity.automation.emptyTitle")}
              description={t("opsSecurity.automation.emptyDesc")}
            />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">{t("common.name")}</TableHead>
                  <TableHead>{t("opsSecurity.automation.colAction")}</TableHead>
                  <TableHead>{t("opsSecurity.automation.colCron")}</TableHead>
                  <TableHead>{t("opsSecurity.automation.colLastStatus")}</TableHead>
                  {admin ? <TableHead className="pr-6 text-right">{t("common.actions")}</TableHead> : null}
                </TableRow>
              </TableHeader>
              <TableBody>
                {schedules.map((item) => (
                  <TableRow key={item.id}>
                    <TableCell className="pl-6 font-medium">{item.name}</TableCell>
                    <TableCell className="font-mono text-xs">{item.action}</TableCell>
                    <TableCell className="font-mono text-xs text-muted-foreground">{item.cron_expr}</TableCell>
                    <TableCell>
                      <Badge variant="outline">{item.last_status ?? t("opsSecurity.automation.statusPending")}</Badge>
                    </TableCell>
                    {admin ? (
                      <TableCell className="pr-6 text-right">
                        <div className="flex justify-end gap-1">
                          <Button
                            size="icon"
                            variant="outline"
                            aria-label={t("opsSecurity.automation.runAria", { name: item.name })}
                            onClick={() => runSched.mutate(item.id)}
                          >
                            <Play className="size-3.5" aria-hidden="true" />
                          </Button>
                          <Button
                            size="icon"
                            variant="ghost"
                            aria-label={t("opsSecurity.automation.deleteAria", { name: item.name })}
                            onClick={() => delSched.mutate(item.id)}
                          >
                            <Trash2 className="size-3.5 text-destructive" aria-hidden="true" />
                          </Button>
                        </div>
                      </TableCell>
                    ) : null}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      {admin ? (
        <Dialog open={createOpen} onOpenChange={setCreateOpen}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>{t("opsSecurity.automation.dialogTitle")}</DialogTitle>
              <DialogDescription>{t("opsSecurity.automation.dialogDesc")}</DialogDescription>
            </DialogHeader>
            <form
              className="space-y-4"
              onSubmit={(e) => {
                e.preventDefault();
                createSched.mutate(
                  {
                    name: schedName,
                    action: schedAction,
                    cron_expr: cronExpr,
                    vm_id: schedVmId === "__none__" ? null : schedVmId,
                    payload: schedAction === "snapshot" ? { live: true } : {},
                  },
                  {
                    onSuccess: () => {
                      toast({ title: t("opsSecurity.automation.createdToast") });
                      setCreateOpen(false);
                    },
                    onError: (err) =>
                      toast({
                        variant: "destructive",
                        title: t("opsSecurity.monitoring.failedToast"),
                        description: err.message,
                      }),
                  }
                );
              }}
            >
              <Field label={t("common.name")} required>
                <Input value={schedName} onChange={(e) => setSchedName(e.target.value)} />
              </Field>
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label={t("opsSecurity.automation.actionLabel")} required>
                  <Select
                    value={schedAction}
                    onValueChange={(v) =>
                      setSchedAction(v as "sample_usage" | "start" | "shutdown" | "snapshot" | "backup")
                    }
                  >
                    <SelectTrigger>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="sample_usage">sample_usage</SelectItem>
                      <SelectItem value="start">start</SelectItem>
                      <SelectItem value="shutdown">shutdown</SelectItem>
                      <SelectItem value="snapshot">snapshot</SelectItem>
                      <SelectItem value="backup">backup</SelectItem>
                    </SelectContent>
                  </Select>
                </Field>
                <Field label={t("opsSecurity.automation.targetVmLabel")}>
                  <ResourceSelect
                    value={schedVmId}
                    onValueChange={setSchedVmId}
                    title={t("opsSecurity.automation.targetVmLabel")}
                    options={[
                      { value: "__none__", label: t("opsSecurity.automation.noTargetVm") },
                      ...vms.map((vm) => ({
                        value: vm.id,
                        label: vm.display_name,
                        filters: { [t("workloads.colNode")]: vm.node_name, [t("common.status")]: vm.observed_state ?? t("common.unknown") },
                        keywords: [vm.libvirt_uuid, vm.name],
                      })),
                    ]}
                  />
                </Field>
              </div>
              <Field label={t("opsSecurity.automation.cronLabel")} required>
                <Input value={cronExpr} onChange={(e) => setCronExpr(e.target.value)} className="font-mono text-xs" />
              </Field>
              <DialogFooter className="pt-2">
                <Button type="button" variant="outline" onClick={() => setCreateOpen(false)}>
                  {t("common.cancel")}
                </Button>
                <Button type="submit" disabled={!schedName.trim() || !cronExpr.trim() || createSched.isPending}>
                  {t("opsSecurity.automation.createSubmit")}
                </Button>
              </DialogFooter>
            </form>
          </DialogContent>
        </Dialog>
      ) : null}
    </div>
  );
}

export function ProfilesSection({ admin }: { admin: boolean }) {
  const { t } = useI18n();
  const { toast } = useToast();
  const profilesQuery = useResourceProfiles();
  const createProfile = useCreateResourceProfile();
  const [createOpen, setCreateOpen] = React.useState(false);
  const [profileName, setProfileName] = React.useState("std-4x8");
  const [vcpus, setVcpus] = React.useState("4");
  const [memoryMib, setMemoryMib] = React.useState("8192");
  const profiles = profilesQuery.data ?? [];

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.operations")}
        title={t("nav.sections.profiles")}
        description={t("sections.descriptions.profiles")}
        actions={
          admin ? (
            <Button onClick={() => setCreateOpen(true)} className="gap-1.5">
              <Plus className="size-4" aria-hidden="true" />
              {t("opsSecurity.profiles.newProfile")}
            </Button>
          ) : null
        }
      />

      <Card>
        <CardHeader className="border-b pb-4">
          <CardTitle className="flex items-center gap-2">
            <Sliders className="size-4 text-primary" aria-hidden="true" />
            {t("opsSecurity.profiles.cardTitle", { count: profiles.length })}
          </CardTitle>
        </CardHeader>
        <CardContent className="p-0">
          {profiles.length === 0 ? (
            <EmptyState
              icon={Sliders}
              title={t("opsSecurity.profiles.emptyTitle")}
              description={t("opsSecurity.profiles.emptyDesc")}
            />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">{t("common.name")}</TableHead>
                  <TableHead>{t("opsSecurity.profiles.colKind")}</TableHead>
                  <TableHead className="pr-6">{t("opsSecurity.profiles.colSpec")}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {profiles.map((p) => (
                  <TableRow key={p.id}>
                    <TableCell className="pl-6 font-medium">{p.name}</TableCell>
                    <TableCell>
                      <Badge variant="outline">{p.kind}</Badge>
                    </TableCell>
                    <TableCell className="pr-6 font-mono text-xs text-muted-foreground">
                      {JSON.stringify(p.spec)}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      {admin ? (
        <Dialog open={createOpen} onOpenChange={setCreateOpen}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>{t("opsSecurity.profiles.dialogTitle")}</DialogTitle>
              <DialogDescription>{t("opsSecurity.profiles.dialogDesc")}</DialogDescription>
            </DialogHeader>
            <form
              className="space-y-4"
              onSubmit={(e) => {
                e.preventDefault();
                createProfile.mutate(
                  {
                    kind: "vm",
                    name: profileName,
                    description: t("opsSecurity.profiles.profileDescriptionTemplate", { vcpus, memoryMib }),
                    spec: { vcpus: Number(vcpus) || 4, memory_mib: Number(memoryMib) || 8192 },
                  },
                  {
                    onSuccess: () => {
                      toast({ title: t("opsSecurity.profiles.savedToast") });
                      setCreateOpen(false);
                    },
                    onError: (err) =>
                      toast({
                        variant: "destructive",
                        title: t("opsSecurity.monitoring.failedToast"),
                        description: err.message,
                      }),
                  }
                );
              }}
            >
              <Field label={t("opsSecurity.profiles.nameLabel")} required>
                <Input value={profileName} onChange={(e) => setProfileName(e.target.value)} />
              </Field>
              <div className="grid grid-cols-2 gap-3">
                <Field label={t("units.vcpus")}>
                  <Input type="number" min={1} value={vcpus} onChange={(e) => setVcpus(e.target.value)} />
                </Field>
                <Field label={t("opsSecurity.profiles.memoryMibLabel")}>
                  <Input type="number" min={256} value={memoryMib} onChange={(e) => setMemoryMib(e.target.value)} />
                </Field>
              </div>
              <DialogFooter className="pt-2">
                <Button type="button" variant="outline" onClick={() => setCreateOpen(false)}>
                  {t("common.cancel")}
                </Button>
                <Button type="submit" disabled={!profileName.trim() || createProfile.isPending}>
                  {t("opsSecurity.profiles.saveSubmit")}
                </Button>
              </DialogFooter>
            </form>
          </DialogContent>
        </Dialog>
      ) : null}
    </div>
  );
}

export function ApiTokensSection({ admin }: { admin: boolean }) {
  const { t } = useI18n();
  const { toast } = useToast();
  const tokensQuery = useApiTokens({ enabled: admin });
  const createToken = useCreateApiToken();
  const revokeToken = useRevokeApiToken();

  const [createOpen, setCreateOpen] = React.useState(false);
  const [tokenName, setTokenName] = React.useState("terraform-ci");
  const [revealedToken, setRevealedToken] = React.useState<string | null>(null);
  const tokens = tokensQuery.data ?? [];

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.operations")}
        title={t("nav.sections.api-tokens")}
        description={t("sections.descriptions.api-tokens")}
        actions={
          admin ? (
            <Button onClick={() => setCreateOpen(true)} className="gap-1.5">
              <Plus className="size-4" aria-hidden="true" />
              {t("opsSecurity.apiTokens.mintBtn")}
            </Button>
          ) : null
        }
      />

      {revealedToken ? (
        <div className="flex items-center justify-between gap-2 rounded-lg border bg-muted p-4 font-mono text-xs">
          <div className="min-w-0 space-y-1">
            <p className="font-sans text-xs font-medium text-foreground">{t("opsSecurity.apiTokens.revealedNotice")}</p>
            <p className="break-all">{revealedToken}</p>
          </div>
          <Button size="sm" variant="outline" onClick={() => navigator.clipboard?.writeText(revealedToken)} className="gap-1.5">
            <Copy className="size-3.5" aria-hidden="true" />
            {t("common.copy")}
          </Button>
        </div>
      ) : null}

      <Card>
        <CardHeader className="border-b pb-4">
          <CardTitle className="flex items-center gap-2">
            <KeyRound className="size-4 text-primary" aria-hidden="true" />
            {t("opsSecurity.apiTokens.cardTitle", { count: tokens.length })}
          </CardTitle>
        </CardHeader>
        <CardContent className="p-0">
          {tokens.length === 0 ? (
            <EmptyState
              icon={KeyRound}
              title={t("opsSecurity.apiTokens.emptyTitle")}
              description={t("opsSecurity.apiTokens.emptyDesc")}
            />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">{t("common.name")}</TableHead>
                  <TableHead>{t("opsSecurity.apiTokens.colPrefix")}</TableHead>
                  <TableHead>{t("common.status")}</TableHead>
                  <TableHead className="pr-6 text-right">{t("opsSecurity.apiTokens.colAction")}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {tokens.map((tok) => (
                  <TableRow key={tok.id}>
                    <TableCell className="pl-6 font-medium">{tok.name}</TableCell>
                    <TableCell className="font-mono text-xs">{tok.token_prefix}…</TableCell>
                    <TableCell>
                      <StatusBadge status={tok.revoked ? "revoked" : "active"} />
                    </TableCell>
                    <TableCell className="pr-6 text-right">
                      {!tok.revoked ? (
                        <Button size="sm" variant="ghost" onClick={() => revokeToken.mutate(tok.id)}>
                          {t("opsSecurity.apiTokens.revoke")}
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

      {admin ? (
        <Dialog open={createOpen} onOpenChange={setCreateOpen}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>{t("opsSecurity.apiTokens.dialogTitle")}</DialogTitle>
              <DialogDescription>{t("opsSecurity.apiTokens.dialogDesc")}</DialogDescription>
            </DialogHeader>
            <form
              className="space-y-4"
              onSubmit={(e) => {
                e.preventDefault();
                createToken.mutate(
                  { name: tokenName, platform_admin: true, expires_in_days: 90 },
                  {
                    onSuccess: (created) => {
                      setRevealedToken(created.plaintext_token);
                      setCreateOpen(false);
                      toast({
                        title: t("opsSecurity.apiTokens.createdTitle"),
                        description: t("opsSecurity.apiTokens.createdDesc"),
                      });
                    },
                    onError: (err) =>
                      toast({
                        variant: "destructive",
                        title: t("opsSecurity.monitoring.failedToast"),
                        description: err.message,
                      }),
                  }
                );
              }}
            >
              <Field label={t("opsSecurity.apiTokens.labelField")} required>
                <Input value={tokenName} onChange={(e) => setTokenName(e.target.value)} />
              </Field>
              <DialogFooter className="pt-2">
                <Button type="button" variant="outline" onClick={() => setCreateOpen(false)}>
                  {t("common.cancel")}
                </Button>
                <Button type="submit" disabled={!tokenName.trim() || createToken.isPending}>
                  {t("opsSecurity.apiTokens.mintSubmit")}
                </Button>
              </DialogFooter>
            </form>
          </DialogContent>
        </Dialog>
      ) : null}
    </div>
  );
}
