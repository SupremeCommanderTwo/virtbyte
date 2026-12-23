"use client";

import { ArrowRight, Cpu, HardDrive, ListChecks, MemoryStick, Plus, Server } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useComputeEvents, useManagedVms, useTasks } from "@/queries/compute";
import { useProject, useUsage } from "@/queries/projects";
import { usePools } from "@/queries/storage";
import { CopyButton } from "../copy-button";
import { EmptyState } from "../empty-state";
import { FreeSpace } from "../free-space";
import { useI18n } from "../i18n-provider";
import { SectionHeader } from "../section-header";
import { StatCard } from "../stat-card";
import { StatusBadge } from "../status-badge";
import { MyQuotasCard } from "../user-quotas-panel";
import type { SectionId } from "../types";

export function OverviewSection({
  projectId,
  projectName,
  admin,
  permissions = [],
  onNavigate,
}: {
  projectId: string;
  projectName: string;
  admin: boolean;
  permissions?: readonly string[];
  onNavigate: (section: SectionId) => void;
}) {
  const { t, formatAge, formatBytes } = useI18n();
  const canViewStorage =
    admin ||
    permissions.some((perm) => ["storage.view", "storage.manage", "vm.provision", "disk.view", "disk.manage"].includes(perm));
  const canProvision = admin || permissions.includes("vm.provision");
  const project = useProject(projectId);
  const usage = useUsage(projectId);
  const vmsQuery = useManagedVms(projectId);
  const poolsQuery = usePools({ enabled: canViewStorage });
  const tasksQuery = useTasks(projectId);
  const eventsQuery = useComputeEvents(projectId);

  const vms = vmsQuery.data ?? [];
  const activeVms = vms.filter((vm) => !vm.deleted_at_unix_ms);
  const runningVms = activeVms.filter((vm) => vm.observed_state === "running");
  const pools = poolsQuery.data ?? [];
  const tasks = tasksQuery.data ?? [];
  const attentionTasks = tasks.filter(
    (task) => task.requires_operator || task.status === "FAILED" || task.status === "PENDING"
  );
  const recentEvents = eventsQuery.data?.pages.flatMap((page) => page.items).slice(0, 6) ?? [];

  const totalPoolBytes = pools.reduce((sum, pool) => sum + pool.capacity_bytes, 0);
  const freePoolBytes = pools.reduce((sum, pool) => sum + pool.available_bytes, 0);
  const activePools = pools.filter((pool) => pool.state === "running" && !pool.stale).length;

  const u = usage.data;
  const quota = u ?? project.data;

  return (
    <div className="space-y-5">
      <SectionHeader
        eyebrow={t("overview.eyebrow")}
        title={project.data?.name ?? (projectName || t("overview.titleFallback"))}
        description={
          quota && [quota.max_vms, quota.max_vcpus, quota.max_memory_bytes].every(Number.isFinite)
            ? t("overview.ceilings", {
                vms: quota.max_vms,
                vcpus: quota.max_vcpus,
                memory: formatBytes(quota.max_memory_bytes),
              })
            : t("overview.defaultDescription")
        }
        actions={
          <div className="flex items-center gap-2">
            <span className="hidden items-center gap-1 rounded-md border bg-muted/40 px-2.5 py-1 font-mono text-xs text-muted-foreground sm:inline-flex">
              {projectId.slice(0, 8)}
              <CopyButton value={projectId} label={t("overview.copyProjectUuid")} />
            </span>
            {canProvision ? (
              <Button onClick={() => onNavigate("workloads")} className="gap-1.5">
                <Plus className="size-4" aria-hidden="true" />
                {t("overview.newVm")}
              </Button>
            ) : null}
          </div>
        }
      />

      <div className="vb-capacity-strip min-[375px]:grid-cols-2 xl:grid-cols-4">
        <StatCard
          label={t("overview.statVms")}
          value={u ? `${u.used_vms} / ${u.max_vms}` : `${activeVms.length}`}
          hint={u ? t("overview.statVmsDetail", { running: runningVms.length, max: u.max_vms }) : t("common.loading")}
          used={u?.used_vms}
          total={u?.max_vms}
          icon={Server}
        />
        <StatCard
          label={t("overview.statVcpus")}
          value={u ? `${u.used_vcpus} / ${u.max_vcpus}` : "—"}
          hint={u ? t("overview.statVcpusDetail", { max: u.max_vcpus }) : t("common.loading")}
          used={u?.used_vcpus}
          total={u?.max_vcpus}
          icon={Cpu}
        />
        <StatCard
          label={t("overview.statMemory")}
          value={u ? formatBytes(u.used_memory_bytes) : "—"}
          hint={u ? t("overview.statMemoryDetail", { max: formatBytes(u.max_memory_bytes) }) : t("common.loading")}
          used={u?.used_memory_bytes}
          total={u?.max_memory_bytes}
          icon={MemoryStick}
        />
        <StatCard
          label={t("overview.statPools")}
          value={canViewStorage ? (pools.length > 0 ? formatBytes(freePoolBytes) : "—") : t("common.disabled")}
          hint={
            canViewStorage
              ? pools.length > 0
                ? t("overview.statPoolsDetail", { active: activePools, free: formatBytes(freePoolBytes) })
                : t("common.noResults")
              : t("overview.statStorageHidden")
          }
          used={canViewStorage && totalPoolBytes > 0 ? totalPoolBytes - freePoolBytes : undefined}
          total={canViewStorage && totalPoolBytes > 0 ? totalPoolBytes : undefined}
          icon={HardDrive}
        />
      </div>

      <MyQuotasCard projectId={projectId} />

      <div className="grid gap-6 lg:grid-cols-5">
        <Card className="lg:col-span-3">
          <CardHeader className="flex flex-row items-center justify-between gap-4 border-b pb-4">
            <div>
              <CardTitle>{t("overview.recentVms")}</CardTitle>
              <CardDescription>{t("overview.recentVmsDesc")}</CardDescription>
            </div>
            <Button variant="ghost" size="sm" onClick={() => onNavigate("workloads")} className="gap-1">
              {t("overview.viewAll")}
              <ArrowRight className="size-3.5" aria-hidden="true" />
            </Button>
          </CardHeader>
          <CardContent className="p-0">
            {activeVms.length === 0 ? (
              <EmptyState
                icon={Server}
                title={t("overview.noVmsTitle")}
                description={t("overview.noVmsDesc")}
                action={
                  <Button variant="outline" size="sm" onClick={() => onNavigate("workloads")}>
                    {t("nav.sections.workloads")}
                  </Button>
                }
              />
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="pl-6">{t("workloads.colName")}</TableHead>
                    <TableHead>{t("workloads.colNode")}</TableHead>
                    <TableHead>{t("workloads.colCompute")}</TableHead>
                    <TableHead className="pr-6">{t("workloads.colState")}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {activeVms.slice(0, 6).map((vm) => (
                    <TableRow key={vm.id}>
                      <TableCell className="pl-6">
                        <div className="flex flex-col">
                          <span className="font-medium text-foreground">{vm.display_name}</span>
                          {vm.display_name !== vm.name ? (
                            <span className="font-mono text-[11px] text-muted-foreground">{vm.name}</span>
                          ) : null}
                        </div>
                      </TableCell>
                      <TableCell className="text-muted-foreground">{vm.node_name}</TableCell>
                      <TableCell className="tabular-nums text-muted-foreground">
                        {vm.vcpus} {t("units.vcpu")} · {formatBytes(vm.memory_bytes)}
                      </TableCell>
                      <TableCell className="pr-6">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <StatusBadge status={vm.observed_state ?? "unknown"} />
                          {vm.stale ? <StatusBadge status="stale" /> : null}
                        </div>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </CardContent>
        </Card>

        <Card className="lg:col-span-2">
          <CardHeader className="flex flex-row items-center justify-between gap-4 border-b pb-4">
            <div>
              <CardTitle>{t("overview.attentionTasks")}</CardTitle>
              <CardDescription>{t("overview.attentionTasksDesc")}</CardDescription>
            </div>
            <Button variant="ghost" size="sm" onClick={() => onNavigate("tasks")} className="gap-1">
              {t("nav.sections.tasks")}
              <ArrowRight className="size-3.5" aria-hidden="true" />
            </Button>
          </CardHeader>
          <CardContent className="space-y-5">
            {attentionTasks.length > 0 ? (
              <div className="space-y-2">
                <p className="text-xs font-medium uppercase tracking-wider text-muted-foreground">
                  {t("workloads.attentionOnly")} ({attentionTasks.length})
                </p>
                <div className="space-y-2">
                  {attentionTasks.slice(0, 4).map((task) => (
                    <div
                      key={task.id}
                      className="flex items-start justify-between gap-3 rounded-lg border bg-muted/30 px-3 py-2.5"
                    >
                      <div className="min-w-0 space-y-0.5">
                        <div className="flex items-center gap-2">
                          <span className="text-xs font-medium text-foreground">
                            {task.kind.replace(/_/g, " ")}
                          </span>
                          <Badge variant="outline" className="text-[10px]">
                            {task.stage}
                          </Badge>
                        </div>
                        {task.last_error ? (
                          <p className="truncate text-xs text-destructive">{task.last_error}</p>
                        ) : (
                          <p className="text-xs text-muted-foreground">{formatAge(task.created_at_unix_ms)}</p>
                        )}
                      </div>
                      <StatusBadge status={task.requires_operator ? "recovery_required" : task.status} />
                    </div>
                  ))}
                </div>
              </div>
            ) : (
              <p className="text-xs text-muted-foreground">{t("overview.noAttentionTasks")}</p>
            )}

            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <p className="text-xs font-medium uppercase tracking-wider text-muted-foreground">
                  {t("overview.recentActivity")}
                </p>
                <button
                  type="button"
                  onClick={() => onNavigate("activity")}
                  className="text-xs font-medium text-primary hover:underline"
                >
                  {t("overview.viewAll")}
                </button>
              </div>
              {recentEvents.length === 0 ? (
                <div className="flex items-center gap-2 rounded-lg border border-dashed px-3 py-4 text-xs text-muted-foreground">
                  <ListChecks className="size-4 shrink-0" aria-hidden="true" />
                  <span>{t("overview.noActivity")}</span>
                </div>
              ) : (
                <ul className="divide-y rounded-lg border">
                  {recentEvents.map((event) => (
                    <li key={event.id} className="flex items-center justify-between gap-3 px-3 py-2 text-xs">
                      <div className="min-w-0">
                        <p className="truncate font-medium text-foreground">{event.action}</p>
                        <p className="truncate text-muted-foreground">{event.actor}</p>
                      </div>
                      <span className="shrink-0 tabular-nums text-muted-foreground">
                        {formatAge(event.recorded_at_unix_ms)}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </CardContent>
        </Card>
      </div>

      {admin ? (
        <Card>
          <CardHeader className="flex flex-row items-center justify-between gap-4 border-b pb-4">
            <div>
              <CardTitle>{t("overview.poolCapacity")}</CardTitle>
              <CardDescription>{t("overview.poolCapacityDesc")}</CardDescription>
            </div>
            <Button variant="ghost" size="sm" onClick={() => onNavigate("storage")} className="gap-1">
              {t("nav.sections.storage")}
              <ArrowRight className="size-3.5" aria-hidden="true" />
            </Button>
          </CardHeader>
          <CardContent className="p-0">
            {pools.length === 0 ? (
              <EmptyState
                icon={HardDrive}
                title={t("common.noResults")}
                description={t("overview.poolCapacityDesc")}
              />
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="pl-6">{t("common.name")}</TableHead>
                    <TableHead>{t("workloads.colNode")}</TableHead>
                    <TableHead>{t("computeCatalog.overview.colType")}</TableHead>
                    <TableHead>{t("common.status")}</TableHead>
                    <TableHead className="pr-6">{t("overview.poolCapacity")}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {pools.slice(0, 6).map((pool) => (
                    <TableRow key={pool.id}>
                      <TableCell className="pl-6 font-medium text-foreground">{pool.name}</TableCell>
                      <TableCell className="text-muted-foreground">{pool.node_name}</TableCell>
                      <TableCell className="font-mono text-xs text-muted-foreground">{pool.type}</TableCell>
                      <TableCell>
                        <div className="flex items-center gap-1.5">
                          <StatusBadge status={pool.state} />
                          {pool.stale ? <StatusBadge status="stale" /> : null}
                        </div>
                      </TableCell>
                      <TableCell className="pr-6">
                        <FreeSpace
                          freeBytes={pool.available_bytes}
                          capacityBytes={pool.capacity_bytes}
                          healthy={pool.state === "running" && !pool.stale}
                        />
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </CardContent>
        </Card>
      ) : null}
    </div>
  );
}
