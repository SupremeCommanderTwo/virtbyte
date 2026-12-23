"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import { Gauge, Loader2, Trash2 } from "lucide-react";
import type { UserProfileView, UserQuotaStatusView, UserQuotaUpsertRequest } from "@/api/types";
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

import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useToast } from "@/hooks/use-toast";
import { translate, type Locale } from "@/lib/i18n";
import { useProjectMembers } from "@/queries/projects";
import {
  useDeleteGlobalUserQuota,
  useDeleteProjectUserQuota,
  useMyQuotas,
  useProjectUserQuotas,
  useUpsertGlobalUserQuota,
  useUpsertProjectUserQuota,
  useUserQuotas,
} from "@/queries/user-quotas";
import { EmptyState } from "./empty-state";
import { Field } from "./form-bits";
import { useI18n } from "./i18n-provider";

const MIB = 1024 * 1024;
const GIB = 1024 * 1024 * 1024;

interface MetricRow {
  label: string;
  used: number;
  limit: number | null | undefined;
  format: (value: number) => string;
}

function quotaMetrics(
  quota: UserQuotaStatusView,
  locale: Locale,
  fmtBytes: (bytes: number | null | undefined) => string
): MetricRow[] {
  const { used } = quota;
  return [
    { label: translate(locale, "coreUi.quotas.metricVms"), used: used.vms, limit: quota.max_vms, format: (v) => String(v) },
    { label: translate(locale, "units.vcpus"), used: used.vcpus, limit: quota.max_vcpus, format: (v) => String(v) },
    { label: translate(locale, "coreUi.quotas.metricMemory"), used: used.memory_bytes, limit: quota.max_memory_bytes, format: fmtBytes },
    { label: translate(locale, "coreUi.quotas.metricDisk"), used: used.disk_bytes, limit: quota.max_disk_bytes, format: fmtBytes },
    { label: translate(locale, "coreUi.quotas.metricSnapshots"), used: used.snapshot_bytes, limit: quota.max_snapshot_bytes, format: fmtBytes },
    { label: translate(locale, "coreUi.quotas.metricBackups"), used: used.backup_bytes, limit: quota.max_backup_bytes, format: fmtBytes },
  ];
}

function QuotaMeterGrid({ quota }: { quota: UserQuotaStatusView }) {
  const { locale, formatBytes } = useI18n();
  return (
    <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
      {quotaMetrics(quota, locale, formatBytes).map((m) => {
        const pct = m.limit != null && m.limit > 0 ? Math.min(100, (m.used / m.limit) * 100) : m.limit === 0 && m.used > 0 ? 100 : 0;
        return (
          <div key={m.label} className="space-y-1.5 rounded-lg border bg-muted/20 p-2.5">
            <div className="flex items-center justify-between text-xs">
              <span className="font-medium text-foreground">{m.label}</span>
              <span className="font-mono text-muted-foreground">
                {m.format(m.used)} / {m.limit != null ? m.format(m.limit) : "∞"}
              </span>
            </div>
            <Progress value={m.limit != null ? pct : 0} />
          </div>
        );
      })}
    </div>
  );
}

function toInputInt(value: number | null | undefined, divisor = 1): string {
  if (value == null) return "";
  return String(Math.round(value / divisor));
}

function parseOptionalInt(raw: string, multiplier = 1): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const n = Number(trimmed);
  if (!Number.isFinite(n) || n < 0) return null;
  return Math.floor(n) * multiplier;
}

function QuotaLimitEditor({
  existing,
  saving,
  deleting,
  onSave,
  onDelete,
  onCancel,
}: {
  existing: UserQuotaStatusView | null;
  saving: boolean;
  deleting: boolean;
  onSave: (body: UserQuotaUpsertRequest) => void;
  onDelete?: () => void;
  onCancel?: () => void;
}) {
  const { t } = useI18n();
  const [maxVms, setMaxVms] = React.useState(toInputInt(existing?.max_vms));
  const [maxVcpus, setMaxVcpus] = React.useState(toInputInt(existing?.max_vcpus));
  const [maxMemoryMib, setMaxMemoryMib] = React.useState(toInputInt(existing?.max_memory_bytes, MIB));
  const [maxDiskGib, setMaxDiskGib] = React.useState(toInputInt(existing?.max_disk_bytes, GIB));
  const [maxSnapshotGib, setMaxSnapshotGib] = React.useState(toInputInt(existing?.max_snapshot_bytes, GIB));
  const [maxBackupGib, setMaxBackupGib] = React.useState(toInputInt(existing?.max_backup_bytes, GIB));

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    onSave({
      max_vms: parseOptionalInt(maxVms),
      max_vcpus: parseOptionalInt(maxVcpus),
      max_memory_bytes: parseOptionalInt(maxMemoryMib, MIB),
      max_disk_bytes: parseOptionalInt(maxDiskGib, GIB),
      max_snapshot_bytes: parseOptionalInt(maxSnapshotGib, GIB),
      max_backup_bytes: parseOptionalInt(maxBackupGib, GIB),
    });
  };

  const unlimited = t("coreUi.quotas.unlimitedPlaceholder");

  return (
    <form onSubmit={submit} className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-3">
        <Field label={t("coreUi.quotas.maxVms")}>
          <Input type="number" min={0} placeholder={unlimited} value={maxVms} onChange={(e) => setMaxVms(e.target.value)} />
        </Field>
        <Field label={t("coreUi.quotas.maxVcpus")}>
          <Input type="number" min={0} placeholder={unlimited} value={maxVcpus} onChange={(e) => setMaxVcpus(e.target.value)} />
        </Field>
        <Field label={t("coreUi.quotas.maxMemoryMib")}>
          <Input type="number" min={0} placeholder={unlimited} value={maxMemoryMib} onChange={(e) => setMaxMemoryMib(e.target.value)} />
        </Field>
        <Field label={t("coreUi.quotas.maxDiskGib")}>
          <Input type="number" min={0} placeholder={unlimited} value={maxDiskGib} onChange={(e) => setMaxDiskGib(e.target.value)} />
        </Field>
        <Field label={t("coreUi.quotas.maxSnapshotsGib")}>
          <Input type="number" min={0} placeholder={unlimited} value={maxSnapshotGib} onChange={(e) => setMaxSnapshotGib(e.target.value)} />
        </Field>
        <Field label={t("coreUi.quotas.maxBackupsGib")}>
          <Input type="number" min={0} placeholder={unlimited} value={maxBackupGib} onChange={(e) => setMaxBackupGib(e.target.value)} />
        </Field>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          {existing && onDelete ? (
            <Button type="button" variant="destructive" size="sm" disabled={deleting || saving} onClick={onDelete} className="gap-1.5">
              <Trash2 className="size-3.5" aria-hidden="true" />
              {t("coreUi.quotas.removeQuota")}
            </Button>
          ) : null}
        </div>
        <div className="flex items-center gap-2">
          {onCancel ? (
            <Button type="button" variant="outline" size="sm" onClick={onCancel}>
              {t("common.cancel")}
            </Button>
          ) : null}
          <Button type="submit" size="sm" disabled={saving || deleting} className="gap-1.5">
            {saving ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : null}
            {t("coreUi.quotas.saveLimits")}
          </Button>
        </div>
      </div>
    </form>
  );
}

export function UserQuotasDialog({
  open,
  user,
  projects,
  onOpenChange,
}: {
  open: boolean;
  user: UserProfileView | null;
  projects: Array<{ id: string; name: string }>;
  onOpenChange: (open: boolean) => void;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const userId = user?.id ?? "";
  const quotasQuery = useUserQuotas(userId, { enabled: open && Boolean(userId) });
  const upsertQuota = useUpsertGlobalUserQuota(userId);
  const deleteQuota = useDeleteGlobalUserQuota(userId);
  const [scope, setScope] = React.useState<string>("global");

  const quotas = quotasQuery.data ?? [];
  const selectedProjectId = scope === "global" ? null : scope;
  const activeExisting = quotas.find((q) => (selectedProjectId ? q.project_id === selectedProjectId : q.project_id == null)) ?? null;

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Gauge className="size-4 text-primary" aria-hidden="true" />
            {t("coreUi.quotas.dialogTitle", { name: user?.display_name ?? t("coreUi.userPerms.userFallback") })}
          </DialogTitle>
          <DialogDescription>{t("coreUi.quotas.dialogDesc")}</DialogDescription>
        </DialogHeader>

        <div className="space-y-5">
          {quotas.length > 0 ? (
            <div className="space-y-3">
              {quotas.map((q) => (
                <div key={q.id} className="space-y-2.5 rounded-xl border p-3.5">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <Badge variant={q.project_id ? "outline" : "default"}>
                        {q.project_id ? q.project_name ?? q.project_id.slice(0, 8) : t("coreUi.quotas.globalCap")}
                      </Badge>
                    </div>
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => setScope(q.project_id ?? "global")}
                    >
                      {t("common.edit")}
                    </Button>
                  </div>
                  <QuotaMeterGrid quota={q} />
                </div>
              ))}
            </div>
          ) : (
            <p className="rounded-lg border border-dashed p-3 text-xs text-muted-foreground">
              {t("coreUi.quotas.noneConfigured")}
            </p>
          )}

          <div className="space-y-4 border-t pt-4">
            <Field label={t("coreUi.quotas.targetScope")}>
              <ResourceSelect
                value={scope}
                onValueChange={setScope}
                title={t("coreUi.quotas.targetScope")}
                options={[
                  { value: "global", label: t("coreUi.quotas.scopeGlobal") },
                  ...projects.map((p) => ({ value: p.id, label: t("coreUi.quotas.scopeProject", { name: p.name }) })),
                ]}
              />
            </Field>

            <QuotaLimitEditor
              key={`${userId}:${scope}:${activeExisting?.updated_at_unix_ms ?? "new"}`}
              existing={activeExisting}
              saving={upsertQuota.isPending}
              deleting={deleteQuota.isPending}
              onSave={(body) =>
                upsertQuota.mutate(
                  { body, projectId: selectedProjectId },
                  {
                    onSuccess: () => toast({ title: t("coreUi.quotas.userSaved") }),
                    onError: (e) => toast({ variant: "destructive", title: t("coreUi.quotas.saveFailed"), description: e.message }),
                  }
                )
              }
              onDelete={() =>
                deleteQuota.mutate(selectedProjectId, {
                  onSuccess: () => toast({ title: t("coreUi.quotas.userRemoved") }),
                  onError: (e) => toast({ variant: "destructive", title: t("coreUi.quotas.deleteFailed"), description: e.message }),
                })
              }
            />
          </div>
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            {t("common.close")}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

export function ProjectUserQuotasCard({ projectId, admin }: { projectId: string; admin: boolean }) {
  const { t, formatBytes } = useI18n();
  const { toast } = useToast();
  const quotasQuery = useProjectUserQuotas(projectId);
  const membersQuery = useProjectMembers(projectId, { enabled: admin });
  const upsertMutation = useUpsertProjectUserQuota(projectId);
  const deleteMutation = useDeleteProjectUserQuota(projectId);

  const [selectedUserId, setSelectedUserId] = React.useState<string>("");
  const quotas = quotasQuery.data ?? [];
  const members = membersQuery.data ?? [];
  const activeExisting = quotas.find((q) => q.user_id === selectedUserId) ?? null;

  return (
    <Card>
      <CardHeader className="border-b pb-4">
        <CardTitle className="flex items-center gap-2">
          <Gauge className="size-4 text-primary" aria-hidden="true" />
          {t("coreUi.quotas.projectCardTitle")}
        </CardTitle>
        <CardDescription>{t("coreUi.quotas.projectCardDesc")}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-6 pt-5">
        {quotas.length === 0 ? (
          <EmptyState
            icon={Gauge}
            title={t("coreUi.quotas.projectEmptyTitle")}
            description={admin ? t("coreUi.quotas.projectEmptyAdminDesc") : t("coreUi.quotas.projectEmptyMemberDesc")}
          />
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>{t("coreUi.quotas.colUser")}</TableHead>
                <TableHead>{t("coreUi.quotas.metricVms")}</TableHead>
                <TableHead>{t("units.vcpus")}</TableHead>
                <TableHead>{t("coreUi.quotas.metricMemory")}</TableHead>
                <TableHead>{t("coreUi.quotas.metricDisk")}</TableHead>
                <TableHead>{t("coreUi.quotas.colSnapshotsBackups")}</TableHead>
                {admin ? <TableHead className="text-right">{t("common.actions")}</TableHead> : null}
              </TableRow>
            </TableHeader>
            <TableBody>
              {quotas.map((q) => (
                <TableRow key={q.id}>
                  <TableCell>
                    <p className="font-medium text-foreground">{q.display_name ?? q.username ?? q.user_id.slice(0, 8)}</p>
                    {q.username ? <p className="font-mono text-xs text-muted-foreground">@{q.username}</p> : null}
                  </TableCell>
                  <TableCell className="font-mono text-xs">{q.used.vms} / {q.max_vms ?? "∞"}</TableCell>
                  <TableCell className="font-mono text-xs">{q.used.vcpus} / {q.max_vcpus ?? "∞"}</TableCell>
                  <TableCell className="font-mono text-xs">{formatBytes(q.used.memory_bytes)} / {q.max_memory_bytes != null ? formatBytes(q.max_memory_bytes) : "∞"}</TableCell>
                  <TableCell className="font-mono text-xs">{formatBytes(q.used.disk_bytes)} / {q.max_disk_bytes != null ? formatBytes(q.max_disk_bytes) : "∞"}</TableCell>
                  <TableCell className="font-mono text-xs">
                    {formatBytes(q.used.snapshot_bytes)} / {q.max_snapshot_bytes != null ? formatBytes(q.max_snapshot_bytes) : "∞"} · {formatBytes(q.used.backup_bytes)} / {q.max_backup_bytes != null ? formatBytes(q.max_backup_bytes) : "∞"}
                  </TableCell>
                  {admin ? (
                    <TableCell className="text-right">
                      <div className="inline-flex items-center gap-1">
                        <Button size="sm" variant="outline" onClick={() => setSelectedUserId(q.user_id)}>
                          {t("common.edit")}
                        </Button>
                        <Button
                          size="icon"
                          variant="ghost"
                          aria-label={t("coreUi.quotas.deleteProjectQuotaAria")}
                          disabled={deleteMutation.isPending}
                          onClick={() =>
                            deleteMutation.mutate(q.user_id, {
                              onSuccess: () => toast({ title: t("coreUi.quotas.projectQuotaRemoved") }),
                              onError: (e) => toast({ variant: "destructive", title: t("coreUi.quotas.failed"), description: e.message }),
                            })
                          }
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

        {admin ? (
          <div className="space-y-4 border-t pt-4">
            <Field label={t("coreUi.quotas.configureMember")}>
              <ResourceSelect
                value={selectedUserId}
                onValueChange={setSelectedUserId}
                className="max-w-sm"
                placeholder={t("coreUi.quotas.chooseMember")}
                title={t("coreUi.quotas.configureMember")}
                options={members.map((m) => ({
                  value: m.user_id,
                  label: `${m.display_name ?? m.username ?? m.user_id.slice(0, 8)} (${m.role_name ?? t("coreUi.shell.customPermissions")})`,
                }))}
              />
            </Field>

            {selectedUserId ? (
              <QuotaLimitEditor
                key={`${projectId}:${selectedUserId}:${activeExisting?.updated_at_unix_ms ?? "new"}`}
                existing={activeExisting}
                saving={upsertMutation.isPending}
                deleting={deleteMutation.isPending}
                onSave={(body) =>
                  upsertMutation.mutate(
                    { userId: selectedUserId, body },
                    {
                      onSuccess: () => toast({ title: t("coreUi.quotas.projectQuotaSaved") }),
                      onError: (e) => toast({ variant: "destructive", title: t("coreUi.quotas.saveFailed"), description: e.message }),
                    }
                  )
                }
                onDelete={() =>
                  deleteMutation.mutate(selectedUserId, {
                    onSuccess: () => {
                      toast({ title: t("coreUi.quotas.projectQuotaRemoved") });
                      setSelectedUserId("");
                    },
                    onError: (e) => toast({ variant: "destructive", title: t("coreUi.quotas.deleteFailed"), description: e.message }),
                  })
                }
              />
            ) : null}
          </div>
        ) : null}
      </CardContent>
    </Card>
  );
}

export function MyQuotasCard({ projectId }: { projectId?: string }) {
  const { t } = useI18n();
  const { data } = useMyQuotas();
  if (!data) return null;

  const projectQuotas = data.project_quotas ?? [];
  const projectQuota = projectId ? projectQuotas.find((q) => q.project_id === projectId) ?? null : null;
  if (!data.global_quota && !projectQuota && projectQuotas.length === 0) {
    return null;
  }

  return (
    <Card>
      <CardHeader className="border-b pb-4">
        <CardTitle className="flex items-center gap-2">
          <Gauge className="size-4 text-primary" aria-hidden="true" />
          {t("coreUi.quotas.myCardTitle")}
        </CardTitle>
        <CardDescription>{t("coreUi.quotas.myCardDesc")}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-4 pt-5">
        {data.global_quota ? (
          <div className="space-y-2">
            <Badge>{t("coreUi.quotas.myGlobalBadge")}</Badge>
            <QuotaMeterGrid quota={data.global_quota} />
          </div>
        ) : null}
        {projectQuota ? (
          <div className="space-y-2">
            <Badge variant="outline">
              {t("coreUi.quotas.myProjectBadge", { project: projectQuota.project_name ?? projectQuota.project_id ?? "" })}
            </Badge>
            <QuotaMeterGrid quota={projectQuota} />
          </div>
        ) : null}
      </CardContent>
    </Card>
  );
}
