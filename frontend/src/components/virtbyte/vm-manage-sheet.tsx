"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import { Archive, CalendarClock, HardDrive, Loader2, Monitor, RefreshCw, RotateCcw, Trash2 } from "lucide-react";
import type { BackupView, HardwareProfile, ManagedVm } from "@/api/types";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { useToast } from "@/hooks/use-toast";
import type { MessageKey } from "@/lib/i18n";
import { HARDWARE_CHOICES, hardwareSizingError, normalizeHardware } from "@/lib/hardware";
import { evaluateResizeRefusal } from "@/lib/placement";
import { isManageable } from "@/lib/vm";
import {
  useBackupSchedules,
  useBackups,
  useChangeBackup,
  useCreateBackupSchedule,
  useDeleteBackupSchedule,
} from "@/queries/backups";
import { useAttachableDisks, useDisks, useManagedVm, useReconcileVm, useVmScreenshot } from "@/queries/compute";
import { useManageVm, type DiskFate } from "@/queries/management";
import { useProjectMembers, useTransferOwnership, useUsage } from "@/queries/projects";
import { usePlacementCapacity } from "@/queries/provisioning";
import { useMyQuotas } from "@/queries/user-quotas";
import { CopyButton } from "./copy-button";
import { CheckboxRow, Field, ReviewGroup, ReviewRow, UnitInput } from "./form-bits";
import { HardwareAdvancedSections } from "./hardware-advanced-sections";
import { useI18n } from "./i18n-provider";
import { StatusBadge } from "./status-badge";
import { VmExtensionsCard } from "./vm-extensions-card";
import { VmOnlineOpsCard } from "./vm-online-ops-card";
import { VmResilienceCard } from "./vm-resilience-card";
import { VmSnapshotsTab } from "./vm-snapshots-tab";
import { VmStorageTab } from "./vm-storage-tab";
import { VmTelemetryCard } from "./vm-telemetry-card";

const MIB = 1024 ** 2;

export type VmFeatureKind =
  | "details"
  | "configure"
  | "snapshots"
  | "backups"
  | "storage"
  | "online"
  | "resilience"
  | "extensions"
  | "power";

const FEATURE_META: Record<VmFeatureKind, { titleKey: MessageKey; subtitleKey: MessageKey }> = {
  details: { titleKey: "vmFeatures.detailsTitle", subtitleKey: "vmFeatures.detailsSubtitle" },
  configure: { titleKey: "vmFeatures.configureTitle", subtitleKey: "vmFeatures.configureSubtitle" },
  snapshots: { titleKey: "vmFeatures.snapshotsTitle", subtitleKey: "vmFeatures.snapshotsSubtitle" },
  backups: { titleKey: "vmFeatures.backupsTitle", subtitleKey: "vmFeatures.backupsSubtitle" },
  storage: { titleKey: "vmFeatures.storageTitle", subtitleKey: "vmFeatures.storageSubtitle" },
  online: { titleKey: "vmFeatures.onlineTitle", subtitleKey: "vmFeatures.onlineSubtitle" },
  resilience: { titleKey: "vmFeatures.resilienceTitle", subtitleKey: "vmFeatures.resilienceSubtitle" },
  extensions: { titleKey: "vmFeatures.extensionsTitle", subtitleKey: "vmFeatures.extensionsSubtitle" },
  power: { titleKey: "vmFeatures.powerTitle", subtitleKey: "vmFeatures.powerSubtitle" },
};

export function VmManageSheet({
  projectId,
  vm,
  feature,
  admin,
  canManage = admin,
  currentUserId = null,
  open,
  onOpenChange,
}: {
  projectId: string;
  vm: ManagedVm | null;
  feature: VmFeatureKind;
  admin: boolean;
  canManage?: boolean;
  currentUserId?: string | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const { t } = useI18n();
  const vmQuery = useManagedVm(projectId, open && vm ? vm.id : "");
  const activeVm = vmQuery.data ?? vm;
  if (!activeVm) return null;

  const hardware: HardwareProfile = normalizeHardware(activeVm.hardware as Partial<HardwareProfile>);
  const manageable = (admin || canManage) && isManageable(activeVm);
  const effectiveFeature: VmFeatureKind = manageable ? feature : "details";
  const meta = FEATURE_META[effectiveFeature];

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent side="right" className="w-full overflow-y-auto sm:max-w-2xl">
        <SheetHeader>
          <div className="flex flex-wrap items-center gap-2">
            <SheetTitle>
              {activeVm.display_name} · {t(meta.titleKey)}
            </SheetTitle>
            {activeVm.observed_state ? <StatusBadge status={activeVm.observed_state} /> : null}
            {activeVm.drift_kind ? <StatusBadge status={activeVm.drift_kind} /> : null}
            {activeVm.stale ? <StatusBadge status="stale" /> : null}
          </div>
          <SheetDescription className="flex flex-wrap items-center gap-2">
            <span>{t(meta.subtitleKey)}</span>
            <span>·</span>
            <span>{activeVm.node_name}</span>
            <span>·</span>
            <span>{t("vmOps.manage.generation", { generation: activeVm.generation })}</span>
          </SheetDescription>
        </SheetHeader>

        <div className="space-y-4 p-5">
          {effectiveFeature === "details" && (
            <>
              <VmSpecsView
                projectId={projectId}
                vm={activeVm}
                hardware={hardware}
                admin={admin}
                canTransferOwner={admin || canManage}
                currentUserId={currentUserId}
              />
              {manageable ? <RenameSection projectId={projectId} vm={activeVm} /> : null}
            </>
          )}
          {effectiveFeature === "configure" && (
            <ConfigureSection projectId={projectId} vm={activeVm} initialHardware={hardware} />
          )}
          {effectiveFeature === "snapshots" && <VmSnapshotsTab projectId={projectId} vm={activeVm} />}
          {effectiveFeature === "backups" && <BackupsView projectId={projectId} vm={activeVm} />}
          {effectiveFeature === "storage" && <VmStorageTab projectId={projectId} vm={activeVm} admin={admin} />}
          {effectiveFeature === "online" && <VmOnlineOpsCard projectId={projectId} vm={activeVm} />}
          {effectiveFeature === "resilience" && <VmResilienceCard projectId={projectId} vm={activeVm} />}
          {effectiveFeature === "extensions" && <VmExtensionsCard projectId={projectId} vm={activeVm} />}
          {effectiveFeature === "power" && (
            <div className="space-y-6">
              <ForceStopSection projectId={projectId} vm={activeVm} />
              <DeleteSection projectId={projectId} vm={activeVm} onDone={() => onOpenChange(false)} />
            </div>
          )}
        </div>
      </SheetContent>
    </Sheet>
  );
}

function VmSpecsView({
  projectId,
  vm,
  hardware,
  admin,
  canTransferOwner = false,
  currentUserId = null,
}: {
  projectId: string;
  vm: ManagedVm;
  hardware: HardwareProfile;
  admin: boolean;
  canTransferOwner?: boolean;
  currentUserId?: string | null;
}) {
  const { t, formatBytes } = useI18n();
  const { toast } = useToast();
  const reconcile = useReconcileVm(projectId);
  const membersQuery = useProjectMembers(projectId, { enabled: canTransferOwner });
  const transferOwnership = useTransferOwnership(projectId);
  const disks = useDisks(projectId);
  const isWatchable = vm.adopted && vm.deleted_at_unix_ms == null && (vm.observed_state === "running" || vm.observed_state === "paused");
  const screenshot = useVmScreenshot(projectId, vm.id, { enabled: isWatchable && hardware.video !== "none" });
  const previewUrl = React.useMemo(
    () => (screenshot.data ? URL.createObjectURL(screenshot.data) : null),
    [screenshot.data]
  );

  React.useEffect(() => {
    return () => {
      if (previewUrl) URL.revokeObjectURL(previewUrl);
    };
  }, [previewUrl]);

  const ownedDisks = (disks.data ?? []).filter((d) => d.vm_id === vm.id);
  const attachedDisks = (disks.data ?? []).filter((d) => d.attached_vm_id === vm.id);
  const canReconcile = admin && vm.deleted_at_unix_ms == null && vm.active_task_id == null;

  return (
    <div className="space-y-4">
      {vm.drift_kind ? (
        <Alert>
          <AlertTitle className="flex flex-wrap items-center justify-between gap-2">
            <span>{t("vmOps.manage.driftDetected")}</span>
            {canReconcile ? (
              <Button
                size="sm"
                variant="outline"
                disabled={reconcile.isPending}
                onClick={() =>
                  reconcile.mutate(
                    { vm },
                    {
                      onSuccess: () => toast({ title: t("vmOps.manage.reconcileQueued"), description: vm.display_name }),
                      onError: (err) =>
                        toast({
                          title: t("vmOps.manage.reconcileRefused"),
                          description: err instanceof Error ? err.message : t("vmOps.manage.reconcileFailedFallback"),
                          variant: "destructive",
                        }),
                    }
                  )
                }
                className="gap-1.5"
              >
                {reconcile.isPending ? (
                  <Loader2 className="size-3.5 animate-spin" aria-hidden="true" />
                ) : (
                  <RefreshCw className="size-3.5" aria-hidden="true" />
                )}
                {t("vmOps.manage.reconcileNow")}
              </Button>
            ) : null}
          </AlertTitle>
          <AlertDescription className="text-xs">
            {t("vmOps.manage.observedClassification")} <code className="font-mono">{vm.drift_kind}</code>.
          </AlertDescription>
        </Alert>
      ) : null}

      {isWatchable && hardware.video !== "none" ? (
        <div className="space-y-2 rounded-lg border bg-muted/20 p-3">
          <div className="flex items-center justify-between gap-2">
            <span className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
              <Monitor className="size-3.5" aria-hidden="true" />
              {t("vmOps.manage.screenThumbnail")}
            </span>
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={screenshot.isFetching}
              onClick={() => void screenshot.refetch()}
              className="h-7 gap-1.5 px-2 text-xs"
            >
              <RefreshCw
                className={`size-3 ${screenshot.isFetching ? "animate-spin" : ""}`}
                aria-hidden="true"
              />
              {t("common.refresh")}
            </Button>
          </div>
          {previewUrl ? (
            <img
              src={previewUrl}
              alt={t("vmOps.manage.screenPreviewAlt", { name: vm.display_name })}
              className="aspect-video w-full rounded border bg-black object-contain"
            />
          ) : (
            <p className="py-6 text-center text-xs text-muted-foreground">
              {screenshot.isLoading
                ? t("vmOps.manage.capturingFrame")
                : screenshot.isError
                  ? t("vmOps.manage.previewUnavailable")
                  : t("vmOps.manage.noDisplayFrame")}
            </p>
          )}
        </div>
      ) : null}

      {vm.adopted && vm.deleted_at_unix_ms == null ? <VmTelemetryCard vmId={vm.id} /> : null}

      <ReviewGroup title={t("vmOps.manage.identityCompute")}>
        <ReviewRow label={t("vmOps.manage.vcpus")} value={vm.vcpus} />
        <ReviewRow label={t("vmOps.manage.memory")} value={formatBytes(vm.memory_bytes)} />
        <ReviewRow label={t("vmOps.manage.desiredPower")} value={vm.desired_power} />
        <ReviewRow label={t("vmOps.manage.origin")} value={vm.origin} />
        <ReviewRow
          label={t("vmOps.manage.owner")}
          value={
            canTransferOwner ? (
              <ResourceSelect
                value={vm.owner_user_id ?? "none"}
                disabled={transferOwnership.isPending}
                onValueChange={(val) =>
                  transferOwnership.mutate(
                    {
                      resource_kind: "vm",
                      resource_id: vm.id,
                      owner_user_id: val === "none" ? null : val,
                    },
                    {
                      onSuccess: (updated) =>
                        toast({
                          title: t("vmOps.manage.ownerUpdated"),
                          description: updated.owner_display_name ?? t("vmOps.manage.unassignedPlatform"),
                        }),
                      onError: (err) =>
                        toast({
                          variant: "destructive",
                          title: t("vmOps.manage.transferRefused"),
                          description: err instanceof Error ? err.message : t("vmOps.manage.transferFailedFallback"),
                        }),
                    }
                  )
                }
                className="h-7 w-48 text-xs"
                options={[
                  { value: "none", label: t("vmOps.manage.unassignedPlatform") },
                  ...(membersQuery.data ?? []).map((m) => ({
                    value: m.user_id,
                    label: `${m.display_name}${currentUserId === m.user_id ? t("vmOps.manage.youSuffix") : ""}`,
                  })),
                ]}
              />
            ) : (
              <span className="inline-flex items-center gap-1.5">
                <span>
                  {vm.owner_display_name ??
                    (vm.owner_user_id ? vm.owner_user_id.slice(0, 8) : t("vmOps.manage.platformOwner"))}
                </span>
                {currentUserId != null && vm.owner_user_id === currentUserId ? (
                  <Badge variant="secondary" className="text-[10px]">
                    {t("vmOps.manage.youBadge")}
                  </Badge>
                ) : null}
              </span>
            )
          }
        />
        <ReviewRow
          label={t("vmOps.manage.libvirtUuid")}
          value={
            <span className="inline-flex items-center gap-1">
              <code className="text-xs">{vm.libvirt_uuid}</code>
              <CopyButton value={vm.libvirt_uuid} label={t("vmOps.manage.copyLibvirtUuid")} />
            </span>
          }
        />
      </ReviewGroup>

      <ReviewGroup title={t("vmOps.manage.virtualHardware")}>
        <ReviewRow label={t("vmOps.manage.firmware")} value={hardware.firmware} />
        <ReviewRow label={t("vmOps.manage.cpuMode")} value={hardware.cpu_mode} />
        <ReviewRow label={t("vmOps.manage.diskBusCache")} value={`${hardware.disk_bus} · ${hardware.disk_cache}`} />
        <ReviewRow label={t("vmOps.manage.networkModel")} value={hardware.nic_model} />
        <ReviewRow
          label={t("vmOps.manage.displayLabel")}
          value={t("vmOps.manage.displayValue", { graphics: hardware.graphics, video: hardware.video })}
        />
        <ReviewRow
          label={t("vmOps.manage.devicesLabel")}
          value={t("vmOps.manage.devicesValue", {
            balloon: hardware.balloon ? t("vmOps.manage.on") : t("vmOps.manage.off"),
            rng: hardware.rng ? t("vmOps.manage.on") : t("vmOps.manage.off"),
          })}
        />
      </ReviewGroup>

      <ReviewGroup title={t("vmOps.manage.ownedDisksTitle", { count: ownedDisks.length })}>
        {ownedDisks.length === 0 ? (
          <p className="py-2 text-xs text-muted-foreground">{t("vmOps.manage.noOwnedDisks")}</p>
        ) : (
          ownedDisks.map((disk) => (
            <ReviewRow
              key={disk.id}
              label={
                disk.role === "data"
                  ? t("vmOps.manage.diskRoleData", { slot: disk.slot })
                  : disk.role === "cloud_init"
                    ? t("vmOps.manage.diskRoleCloudInit")
                    : t("vmOps.manage.diskRoleRoot")
              }
              value={
                <span className="inline-flex items-center gap-2">
                  <span>{formatBytes(disk.capacity_bytes)}</span>
                  <StatusBadge status={disk.state} />
                </span>
              }
            />
          ))
        )}
      </ReviewGroup>

      {attachedDisks.length > 0 ? (
        <ReviewGroup title={t("vmOps.manage.attachedRetainedTitle", { count: attachedDisks.length })}>
          {attachedDisks.map((disk) => (
            <ReviewRow
              key={disk.id}
              label={t("vmOps.manage.attachedSlot", { slot: disk.attached_slot ?? "?" })}
              value={
                <span className="inline-flex flex-wrap items-center gap-2">
                  <span className="font-mono text-xs">{disk.volume_name}</span>
                  <span>{formatBytes(disk.capacity_bytes)}</span>
                  <Badge variant="outline">{t("vmOps.manage.fromVm", { name: disk.vm_name })}</Badge>
                </span>
              }
            />
          ))}
        </ReviewGroup>
      ) : null}
    </div>
  );
}

function BackupsView({ projectId, vm }: { projectId: string; vm: ManagedVm }) {
  const { t, formatBytes } = useI18n();
  const { toast } = useToast();
  const backups = useBackups(projectId, vm.id);
  const schedules = useBackupSchedules(projectId, vm.id);
  const changeBackup = useChangeBackup(projectId, vm);
  const createSchedule = useCreateBackupSchedule(projectId, vm.id);
  const deleteSchedule = useDeleteBackupSchedule(projectId, vm.id);

  const [backupName, setBackupName] = React.useState("");
  const [restoring, setRestoring] = React.useState<BackupView | null>(null);
  const [confirmName, setConfirmName] = React.useState("");
  const [schedName, setSchedName] = React.useState("");
  const [cronExpr, setCronExpr] = React.useState("0 2 * * *");
  const [retentionCount, setRetentionCount] = React.useState("7");

  return (
    <div className="space-y-5">
      {(backups.data ?? []).length > 0 ? (
        <div className="divide-y rounded-lg border">
          {(backups.data ?? []).map((backup) => (
            <div key={backup.id} className="flex items-center justify-between gap-3 p-3">
              <div className="min-w-0">
                <div className="flex items-center gap-2">
                  <span className="truncate text-sm font-medium">{backup.name}</span>
                  <StatusBadge status={backup.state} />
                </div>
                <p className="text-xs text-muted-foreground">
                  {backup.size_bytes != null ? formatBytes(backup.size_bytes) : t("vmOps.backups.sizePending")} ·{" "}
                  {t("vmOps.backups.checksumsCount", { count: Object.keys(backup.checksums).length })}
                </p>
                {backup.error ? <p className="text-xs text-destructive">{backup.error}</p> : null}
              </div>
              <div className="flex shrink-0 items-center gap-1.5">
                {backup.state === "READY" ? (
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => {
                      setRestoring(restoring?.id === backup.id ? null : backup);
                      setConfirmName("");
                    }}
                  >
                    <RotateCcw className="size-3.5" aria-hidden="true" />
                    {t("vmOps.backups.restore")}
                  </Button>
                ) : null}
                {backup.state === "READY" || backup.state === "FAILED" ? (
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    disabled={changeBackup.isPending}
                    onClick={() =>
                      changeBackup.mutate(
                        { kind: "delete", backup },
                        { onSuccess: () => toast({ title: t("vmOps.backups.deleteQueued"), description: backup.name }) }
                      )
                    }
                  >
                    <Trash2 className="size-3.5" aria-hidden="true" />
                  </Button>
                ) : null}
              </div>
            </div>
          ))}
        </div>
      ) : (
        <p className="rounded-lg border bg-muted/30 p-4 text-xs text-muted-foreground">
          {t("vmOps.backups.emptyState")}
        </p>
      )}

      {restoring ? (
        <form
          className="space-y-3 rounded-lg border border-destructive/30 bg-destructive/5 p-3"
          onSubmit={(e) => {
            e.preventDefault();
            changeBackup.mutate(
              { kind: "restore", backup: restoring, confirmationName: confirmName },
              {
                onSuccess: () => {
                  toast({ title: t("vmOps.backups.restoreQueued"), description: restoring.name });
                  setRestoring(null);
                  setConfirmName("");
                },
              }
            );
          }}
        >
          <p className="text-xs">
            {t("vmOps.backups.restoreConfirmPrefix")}
            <strong>{restoring.name}</strong>
            {t("vmOps.backups.restoreConfirmSuffix", { vm: vm.display_name })}
          </p>
          <Input value={confirmName} placeholder={restoring.name} onChange={(e) => setConfirmName(e.target.value)} />
          <div className="flex gap-2">
            <Button
              type="submit"
              variant="destructive"
              size="sm"
              disabled={confirmName !== restoring.name || changeBackup.isPending}
            >
              {t("vmOps.backups.confirmRestore")}
            </Button>
            <Button type="button" variant="outline" size="sm" onClick={() => setRestoring(null)}>
              {t("common.cancel")}
            </Button>
          </div>
        </form>
      ) : null}

      <form
        className="space-y-3 rounded-xl border bg-card p-5"
        onSubmit={(e) => {
          e.preventDefault();
          changeBackup.mutate(
            { kind: "create", name: backupName.trim() },
            {
              onSuccess: () => {
                toast({ title: t("vmOps.backups.exportQueued"), description: backupName.trim() });
                setBackupName("");
              },
              onError: (err) =>
                toast({
                  variant: "destructive",
                  title: t("vmOps.backups.exportRefused"),
                  description: err instanceof Error ? err.message : t("vmOps.backups.exportFailedFallback"),
                }),
            }
          );
        }}
      >
        <p className="text-sm font-medium text-foreground">{t("vmOps.backups.exportTitle")}</p>
        <Field label={t("vmOps.backups.backupNameLabel")} htmlFor="backup-name" required>
          <Input
            id="backup-name"
            value={backupName}
            maxLength={128}
            placeholder={t("vmOps.backups.backupNamePlaceholder")}
            onChange={(e) => setBackupName(e.target.value)}
          />
        </Field>
        <Button type="submit" size="sm" disabled={!backupName.trim() || changeBackup.isPending} className="gap-1.5">
          <Archive className="size-3.5" aria-hidden="true" />
          {t("vmOps.backups.exportButton")}
        </Button>
      </form>

      <div className="space-y-3 rounded-xl border bg-card p-5">
        <div className="flex items-center gap-2">
          <CalendarClock className="size-4 text-muted-foreground" aria-hidden="true" />
          <span className="text-sm font-medium">{t("vmOps.backups.schedulesTitle")}</span>
        </div>
        {(schedules.data ?? []).length > 0 ? (
          <div className="divide-y rounded-lg border">
            {(schedules.data ?? []).map((sched) => (
              <div key={sched.id} className="flex items-center justify-between gap-2 px-3 py-2 text-xs">
                <div>
                  <span className="font-medium">{sched.name}</span> ·{" "}
                  <code className="font-mono">{sched.cron_expr}</code> ·{" "}
                  {t("vmOps.backups.keepCount", { count: sched.retention_count })}
                </div>
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  onClick={() =>
                    deleteSchedule.mutate(sched.id, {
                      onSuccess: () => toast({ title: t("vmOps.backups.scheduleRemoved") }),
                    })
                  }
                >
                  <Trash2 className="size-3.5" aria-hidden="true" />
                </Button>
              </div>
            ))}
          </div>
        ) : null}

        <form
          className="grid gap-3 sm:grid-cols-3"
          onSubmit={(e) => {
            e.preventDefault();
            createSchedule.mutate(
              {
                name: schedName.trim(),
                cron_expr: cronExpr.trim(),
                retention_count: Math.max(1, Math.min(100, Number(retentionCount) || 7)),
              },
              {
                onSuccess: () => {
                  toast({ title: t("vmOps.backups.scheduleSaved") });
                  setSchedName("");
                },
                onError: (err) =>
                  toast({
                    variant: "destructive",
                    title: t("vmOps.backups.invalidSchedule"),
                    description: err instanceof Error ? err.message : t("vmOps.backups.scheduleFailedFallback"),
                  }),
              }
            );
          }}
        >
          <Field label={t("vmOps.backups.scheduleNameLabel")} htmlFor="sched-name" required>
            <Input
              id="sched-name"
              value={schedName}
              onChange={(e) => setSchedName(e.target.value)}
              placeholder={t("vmOps.backups.scheduleNamePlaceholder")}
            />
          </Field>
          <Field label={t("vmOps.backups.cronLabel")} htmlFor="sched-cron" required>
            <Input id="sched-cron" value={cronExpr} onChange={(e) => setCronExpr(e.target.value)} className="font-mono text-xs" />
          </Field>
          <Field label={t("vmOps.backups.retainCopiesLabel")} htmlFor="sched-ret" required>
            <Input id="sched-ret" type="number" min={1} max={100} value={retentionCount} onChange={(e) => setRetentionCount(e.target.value)} />
          </Field>
          <div className="sm:col-span-3">
            <Button type="submit" size="sm" variant="outline" disabled={!schedName.trim() || createSchedule.isPending}>
              {t("vmOps.backups.addSchedule")}
            </Button>
          </div>
        </form>
      </div>
    </div>
  );
}

function RenameSection({ projectId, vm }: { projectId: string; vm: ManagedVm }) {
  const { t } = useI18n();
  const [displayName, setDisplayName] = React.useState(vm.display_name);
  const manage = useManageVm(projectId, vm);
  const { toast } = useToast();

  return (
    <form
      className="space-y-3 rounded-xl border bg-card p-5"
      onSubmit={(e) => {
        e.preventDefault();
        manage.mutate(
          { kind: "rename", displayName },
          {
            onSuccess: () => toast({ title: t("vmOps.manage.vmRenamed"), description: displayName }),
            onError: (err) => toast({ title: t("vmOps.manage.renameRefused"), description: err.message, variant: "destructive" }),
          }
        );
      }}
    >
      <Field label={t("vmOps.manage.displayNameLabel")} htmlFor="rename-vm" required>
        <div className="flex gap-2">
          <Input id="rename-vm" value={displayName} maxLength={128} onChange={(e) => setDisplayName(e.target.value)} />
          <Button type="submit" disabled={!displayName.trim() || manage.isPending}>
            {t("common.save")}
          </Button>
        </div>
      </Field>
    </form>
  );
}

const CONFIGURE_FIELD_LABEL_KEYS = {
  firmware: "vmOps.configure.fieldFirmware",
  cpu_mode: "vmOps.configure.fieldCpuMode",
  nic_model: "vmOps.configure.fieldNicModel",
  disk_bus: "vmOps.configure.fieldDiskBus",
  disk_cache: "vmOps.configure.fieldDiskCache",
  video: "vmOps.configure.fieldVideo",
  graphics: "vmOps.configure.fieldGraphics",
} as const satisfies Record<string, MessageKey>;

function ConfigureSection({
  projectId,
  vm,
  initialHardware,
}: {
  projectId: string;
  vm: ManagedVm;
  initialHardware: HardwareProfile;
}) {
  const { t, locale, formatBytes } = useI18n();
  const [vcpus, setVcpus] = React.useState(vm.vcpus);
  const [memoryMib, setMemoryMib] = React.useState(Math.round(vm.memory_bytes / MIB));
  const [hardware, setHardware] = React.useState<HardwareProfile>(() => normalizeHardware(initialHardware));
  const disksQuery = useDisks(projectId);
  const rootPoolId = (disksQuery.data ?? []).find((d) => d.vm_id === vm.id && d.role === "root")?.pool_id;
  const attachableQuery = useAttachableDisks(projectId, { poolId: rootPoolId });
  const currentlyAttached = React.useMemo(
    () => (disksQuery.data ?? []).filter((d) => d.attached_vm_id === vm.id),
    [disksQuery.data, vm.id]
  );
  const [selectedAttachmentIds, setSelectedAttachmentIds] = React.useState<string[] | null>(null);
  const [attachmentSearch, setAttachmentSearch] = React.useState("");
  const effectiveAttachmentIds = selectedAttachmentIds ?? currentlyAttached.map((d) => d.id);
  const attachmentChoices = React.useMemo(() => {
    const byId = new Map(currentlyAttached.map((d) => [d.id, d]));
    for (const d of attachableQuery.data ?? []) {
      if (!byId.has(d.id)) byId.set(d.id, d);
    }
    return [...byId.values()];
  }, [currentlyAttached, attachableQuery.data]);
  const attachmentTerms = attachmentSearch.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean);
  const visibleAttachments = attachmentChoices.filter((disk) => {
    const text = `${disk.volume_name} ${disk.id} ${disk.vm_name}`.toLocaleLowerCase();
    return attachmentTerms.every((term) => text.includes(term));
  });
  const sizingError = hardwareSizingError(vcpus, memoryMib, hardware, locale);
  const capacityQuery = usePlacementCapacity(projectId);
  const usageQuery = useUsage(projectId);
  const myQuotasQuery = useMyQuotas();
  const hostNode = capacityQuery.data?.nodes.find((n) => n.id === vm.node_id);
  const notStopped = vm.observed_state !== "stopped";
  const resizeError = evaluateResizeRefusal({
    capacity: capacityQuery.data,
    vm,
    targetVcpus: vcpus,
    targetMemoryMib: memoryMib,
    projectUsage: usageQuery.data,
    myQuotas: myQuotasQuery.data,
    projectId,
    locale,
  });
  const attachedRetainedUnsupported =
    effectiveAttachmentIds.length > currentlyAttached.length && hostNode != null && !hostNode.can_retained_disks;
  const blockReason = notStopped
    ? t("vmOps.configure.stopBeforeReconfig", {
        state: vm.observed_state ?? t("vmOps.configure.unobservedState"),
      })
    : attachedRetainedUnsupported
      ? t("vmOps.configure.retainedUnsupported", { host: hostNode?.name ?? vm.node_name })
      : resizeError;
  const manage = useManageVm(projectId, vm);
  const { toast } = useToast();

  return (
    <form
      className="space-y-4 rounded-xl border bg-card p-5"
      onSubmit={(e) => {
        e.preventDefault();
        if (sizingError || blockReason) return;
        manage.mutate(
          {
            kind: "configure",
            vcpus,
            memoryMib,
            hardware,
            attachedDiskIds: selectedAttachmentIds ?? undefined,
          },
          {
            onSuccess: () => toast({ title: t("vmOps.configure.reconfigQueued"), description: vm.display_name }),
            onError: (err) => toast({ title: t("vmOps.configure.reconfigRefused"), description: err.message, variant: "destructive" }),
          }
        );
      }}
    >
      {hostNode ? (
        <div className="flex flex-wrap items-center gap-2 rounded-lg border bg-muted/30 px-3 py-2 text-xs text-muted-foreground">
          <span>{t("vmOps.configure.hostHeadroom", { name: hostNode.name })}</span>
          <Badge variant="secondary">{t("vmOps.configure.maxVcpu", { count: hostNode.available_vcpus + vm.vcpus })}</Badge>
          <Badge variant="secondary">
            {t("vmOps.configure.maxRam", { amount: formatBytes(hostNode.available_memory_bytes + vm.memory_bytes) })}
          </Badge>
        </div>
      ) : null}
      {blockReason ? (
        <Alert variant="destructive">
          <AlertTitle className="text-xs font-semibold">{t("vmOps.configure.cannotApplyTitle")}</AlertTitle>
          <AlertDescription className="text-xs">{blockReason}</AlertDescription>
        </Alert>
      ) : null}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <Field label={t("vmOps.configure.vcpusLabel")} htmlFor="cfg-vcpus" required>
          <UnitInput
            id="cfg-vcpus"
            type="number"
            min={1}
            max={256}
            unit={t("units.vcpu")}
            value={vcpus}
            onChange={(e) => setVcpus(Number(e.target.value))}
          />
        </Field>
        <Field label={t("vmOps.configure.memoryLabel")} htmlFor="cfg-memory" required>
          <UnitInput
            id="cfg-memory"
            type="number"
            min={64}
            unit={t("units.mib")}
            value={memoryMib}
            onChange={(e) => setMemoryMib(Number(e.target.value))}
          />
        </Field>
      </div>
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        {(["firmware", "cpu_mode", "nic_model", "disk_bus", "disk_cache", "video", "graphics"] as const).map((field) => (
          <Field key={field} label={t(CONFIGURE_FIELD_LABEL_KEYS[field])}>
            <Select
              value={String(hardware[field])}
              onValueChange={(val) => setHardware({ ...hardware, [field]: val })}
            >
              <SelectTrigger className="w-full">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {(HARDWARE_CHOICES[field] ?? []).map((choice) => (
                  <SelectItem key={String(choice)} value={String(choice)}>
                    {String(choice)}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </Field>
        ))}
      </div>
      <div className="flex flex-wrap gap-6 pt-1">
        <CheckboxRow
          id="cfg-balloon"
          label={t("vmOps.configure.memoryBalloon")}
          checked={hardware.balloon}
          onCheckedChange={(checked) => setHardware({ ...hardware, balloon: checked })}
        />
        <CheckboxRow
          id="cfg-rng"
          label={t("vmOps.configure.rngDevice")}
          checked={hardware.rng}
          onCheckedChange={(checked) => setHardware({ ...hardware, rng: checked })}
        />
        <CheckboxRow
          id="cfg-serial-console"
          label={t("coreUi.console.protoSerial")}
          checked={hardware.serial_console}
          onCheckedChange={(serial_console) => setHardware({ ...hardware, serial_console })}
        />
      </div>
      <HardwareAdvancedSections
        hardware={hardware}
        onHardwareChange={setHardware}
        vcpus={vcpus}
        memoryMib={memoryMib}
      />
      {attachmentChoices.length > 0 ? (
        <div className="space-y-2 rounded-lg border bg-muted/20 p-3">
          <div className="flex items-center justify-between">
            <p className="text-xs font-medium text-foreground">{t("vmOps.configure.attachedRetainedLabel")}</p>
            <Badge variant="outline" className="text-[11px]">
              {t("vmOps.configure.attachedCount", { count: effectiveAttachmentIds.length })}
            </Badge>
          </div>
          <Input
            value={attachmentSearch}
            onChange={(event) => setAttachmentSearch(event.target.value)}
            placeholder={t("common.searchResources")}
            aria-label={t("vmOps.configure.attachedRetainedLabel")}
          />
          <div className="max-h-40 space-y-1.5 overflow-y-auto">
            {visibleAttachments.length === 0 && (
              <p className="py-3 text-center text-xs text-muted-foreground">{t("common.noResults")}</p>
            )}
            {visibleAttachments.map((disk) => {
              const checked = effectiveAttachmentIds.includes(disk.id);
              return (
                <label key={disk.id} className="flex cursor-pointer items-center justify-between gap-2 rounded border bg-card px-2.5 py-1.5 text-xs">
                  <span className="flex min-w-0 items-center gap-2">
                    <Checkbox
                      checked={checked}
                      onCheckedChange={(val) =>
                        setSelectedAttachmentIds(
                          val === true
                            ? [...effectiveAttachmentIds, disk.id]
                            : effectiveAttachmentIds.filter((id) => id !== disk.id)
                        )
                      }
                    />
                    <span className="truncate font-mono">{disk.volume_name}</span>
                  </span>
                  <span className="shrink-0 text-muted-foreground">{formatBytes(disk.capacity_bytes)}</span>
                </label>
              );
            })}
          </div>
        </div>
      ) : null}
      <Button type="submit" disabled={manage.isPending || Boolean(sizingError) || Boolean(blockReason)}>
        {manage.isPending ? <Loader2 className="size-4 animate-spin" aria-hidden="true" /> : null}
        {t("vmOps.configure.applyConfig")}
      </Button>
      {manage.isError ? (
        <p className="text-xs text-destructive" role="alert">
          {manage.error.message}
        </p>
      ) : null}
    </form>
  );
}

function ForceStopSection({ projectId, vm }: { projectId: string; vm: ManagedVm }) {
  const { t } = useI18n();
  const [reason, setReason] = React.useState("");
  const manage = useManageVm(projectId, vm);
  const { toast } = useToast();

  return (
    <form
      className="space-y-3 rounded-lg border border-destructive/30 bg-destructive/5 p-4"
      onSubmit={(e) => {
        e.preventDefault();
        manage.mutate(
          { kind: "force-stop", reason },
          {
            onSuccess: () => {
              toast({ title: t("vmOps.power.forceStopQueued"), description: vm.display_name });
              setReason("");
            },
            onError: (err) => toast({ title: t("vmOps.power.forceStopRefused"), description: err.message, variant: "destructive" }),
          }
        );
      }}
    >
      <p className="text-sm font-medium text-destructive">{t("vmOps.power.forceStopTitle")}</p>
      <p className="text-xs text-muted-foreground">{t("vmOps.power.forceStopDesc")}</p>
      <Field label={t("vmOps.power.forceStopReasonLabel")} htmlFor="force-stop-reason" required>
        <Input
          id="force-stop-reason"
          value={reason}
          maxLength={1024}
          placeholder={t("vmOps.power.forceStopReasonPlaceholder")}
          onChange={(e) => setReason(e.target.value)}
        />
      </Field>
      <Button type="submit" variant="destructive" size="sm" disabled={!reason.trim() || manage.isPending}>
        {t("vmOps.power.forceStopButton")}
      </Button>
    </form>
  );
}

function DeleteSection({ projectId, vm, onDone }: { projectId: string; vm: ManagedVm; onDone: () => void }) {
  const { t } = useI18n();
  const [disks, setDisks] = React.useState<DiskFate>("retain");
  const [typed, setTyped] = React.useState("");
  const manage = useManageVm(projectId, vm);
  const { toast } = useToast();

  return (
    <form
      className="space-y-3 rounded-lg border border-destructive/30 bg-destructive/5 p-4"
      onSubmit={(e) => {
        e.preventDefault();
        manage.mutate(
          { kind: "delete", confirmationName: typed, disks },
          {
            onSuccess: () => {
              toast({ title: t("vmOps.power.deleteQueued"), description: vm.display_name });
              onDone();
            },
            onError: (err) => toast({ title: t("vmOps.power.deleteRefused"), description: err.message, variant: "destructive" }),
          }
        );
      }}
    >
      <p className="text-sm font-medium text-destructive">{t("vmOps.power.deleteTitle")}</p>
      <Field label={t("vmOps.power.diskFateLabel")}>
        <Select value={disks} onValueChange={(v) => setDisks(v as DiskFate)}>
          <SelectTrigger className="w-full bg-card">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="retain">{t("vmOps.power.diskFateRetain")}</SelectItem>
            <SelectItem value="delete_owned">{t("vmOps.power.diskFateDelete")}</SelectItem>
          </SelectContent>
        </Select>
      </Field>
      <Field label={t("vmOps.power.deleteConfirmLabel", { name: vm.display_name })} htmlFor="delete-vm-confirm" required>
        <Input id="delete-vm-confirm" value={typed} placeholder={vm.display_name} onChange={(e) => setTyped(e.target.value)} />
      </Field>
      <Button type="submit" variant="destructive" size="sm" disabled={typed !== vm.display_name || manage.isPending}>
        <HardDrive className="size-3.5" aria-hidden="true" />
        {t("vmOps.power.deleteButton")}
      </Button>
    </form>
  );
}
