"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import { AlertCircle, Clock, Cpu, HardDriveDownload, KeyRound, Lock, RefreshCw, Shield, Terminal, Usb } from "lucide-react";
import type { ManagedVm } from "@/api/types";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";

import { useToast } from "@/hooks/use-toast";
import {
  useAttachVmHostDevice,
  useBindNicSecurityGroup,
  useDetachVmHostDevice,
  useGuestAgentInspect,
  useGuestFreeze,
  useGuestFstrim,
  useInjectGuestSshKeys,
  useNodeHostDevices,
  useSetGuestPassword,
  useSshKeys,
  useSyncGuestTime,
  useSyncNodeHostDevices,
  useToggleGuestVcpus,
  useVmNics,
} from "@/queries/extensions";
import { useSecurityGroups } from "@/queries/networking";
import { Field } from "./form-bits";
import { useI18n } from "./i18n-provider";

export function VmExtensionsCard({ projectId, vm }: { projectId: string; vm: ManagedVm }) {
  const { t } = useI18n();
  const { toast } = useToast();
  const [inspectEnabled, setInspectEnabled] = React.useState(false);
  const [qgaUser, setQgaUser] = React.useState("ubuntu");
  const [selectedKeyId, setSelectedKeyId] = React.useState("");
  const [qgaPassword, setQgaPassword] = React.useState("");
  const [vcpuMask, setVcpuMask] = React.useState("1");

  const inspectQuery = useGuestAgentInspect(projectId, vm.id, inspectEnabled);
  const freezeMutation = useGuestFreeze(projectId, vm.id);
  const fstrimMutation = useGuestFstrim(projectId, vm.id);
  const syncClockMutation = useSyncGuestTime(projectId, vm.id);
  const toggleVcpuMutation = useToggleGuestVcpus(projectId, vm.id);
  const sshInject = useInjectGuestSshKeys(projectId, vm.id);
  const passwordSet = useSetGuestPassword(projectId, vm.id);

  const devicesQuery = useNodeHostDevices(vm.node_id);
  const syncDevices = useSyncNodeHostDevices(vm.node_id);
  const attachDevice = useAttachVmHostDevice(projectId, vm.id, vm.node_id);
  const detachDevice = useDetachVmHostDevice(projectId, vm.id, vm.node_id);

  const sshVault = useSshKeys(projectId);
  const nicsQuery = useVmNics(projectId, vm.id);
  const secGroupsQuery = useSecurityGroups(projectId);
  const bindNic = useBindNicSecurityGroup(projectId, vm.id);

  const hostDevices = devicesQuery.data ?? [];

  return (
    <div className="space-y-4">
      <Card>
        <CardHeader className="pb-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <CardTitle className="flex items-center gap-2 text-base">
                <Terminal className="size-4 text-primary" aria-hidden="true" />
                {t("vmOps.extensions.qgaTitle")}
              </CardTitle>
              <CardDescription>{t("vmOps.extensions.qgaDesc")}</CardDescription>
            </div>
            <div className="flex flex-wrap gap-2">
              <Button
                size="sm"
                variant="outline"
                disabled={inspectQuery.isFetching}
                onClick={() => {
                  setInspectEnabled(true);
                  void inspectQuery.refetch();
                }}
              >
                <RefreshCw className={inspectQuery.isFetching ? "size-3.5 animate-spin" : "size-3.5"} aria-hidden="true" />
                {t("vmOps.extensions.inspectGuest")}
              </Button>
              <Button
                size="sm"
                variant="secondary"
                disabled={freezeMutation.isPending}
                onClick={() =>
                  freezeMutation.mutate("freeze", {
                    onSuccess: (r) =>
                      toast({
                        title: t("vmOps.extensions.filesystemsFrozen"),
                        description: t("vmOps.extensions.filesystemsFrozenDesc", { count: r.filesystem_count }),
                      }),
                    onError: (e) =>
                      toast({ title: t("vmOps.extensions.freezeFailed"), description: e.message, variant: "destructive" }),
                  })
                }
              >
                <Lock className="size-3.5" aria-hidden="true" />
                {t("vmOps.extensions.freezeButton")}
              </Button>
              <Button
                size="sm"
                variant="outline"
                disabled={freezeMutation.isPending}
                onClick={() =>
                  freezeMutation.mutate("thaw", {
                    onSuccess: (r) =>
                      toast({
                        title: t("vmOps.extensions.filesystemsThawed"),
                        description: t("vmOps.extensions.filesystemsThawedDesc", { count: r.filesystem_count }),
                      }),
                    onError: (e) =>
                      toast({ title: t("vmOps.extensions.thawFailed"), description: e.message, variant: "destructive" }),
                  })
                }
              >
                {t("vmOps.extensions.thawButton")}
              </Button>
              <Button
                size="sm"
                variant="outline"
                disabled={fstrimMutation.isPending}
                onClick={() =>
                  fstrimMutation.mutate(
                    {},
                    {
                      onSuccess: () => toast({ title: t("vmOps.extensions.fstrimDone") }),
                      onError: (e) =>
                        toast({ title: t("vmOps.extensions.fstrimFailed"), description: e.message, variant: "destructive" }),
                    }
                  )
                }
              >
                <HardDriveDownload className="size-3.5" aria-hidden="true" />
                {t("vmOps.extensions.fstrimButton")}
              </Button>
              <Button
                size="sm"
                variant="outline"
                disabled={syncClockMutation.isPending}
                onClick={() =>
                  syncClockMutation.mutate(undefined, {
                    onSuccess: () => toast({ title: t("vmOps.extensions.clockSynced") }),
                    onError: (e) =>
                      toast({ title: t("vmOps.extensions.clockSyncFailed"), description: e.message, variant: "destructive" }),
                  })
                }
              >
                <Clock className="size-3.5" aria-hidden="true" />
                {t("vmOps.extensions.syncClockButton")}
              </Button>
            </div>
          </div>
        </CardHeader>
        <CardContent className="space-y-4">
          {inspectQuery.isFetching ? (
            <p role="status" className="text-sm text-muted-foreground">{t("common.loading")}</p>
          ) : inspectQuery.isError ? (
            <Alert variant="destructive">
              <AlertCircle aria-hidden="true" />
              <AlertDescription className="break-words">{inspectQuery.error.message}</AlertDescription>
            </Alert>
          ) : inspectQuery.data ? (
            <div className="space-y-3 rounded-lg border bg-muted/40 p-3 text-xs">
              <div className="grid gap-2 sm:grid-cols-2">
                <div>
                  <p className="font-medium">{t("vmOps.extensions.guestOsTitle")}</p>
                  <p className="font-mono text-muted-foreground">
                    {[
                      inspectQuery.data.hostname,
                      inspectQuery.data.os_info?.pretty_name ?? inspectQuery.data.os_info?.name,
                      inspectQuery.data.os_info?.kernel_release,
                      inspectQuery.data.timezone,
                    ]
                      .filter(Boolean)
                      .join(" · ") || "—"}
                  </p>
                </div>
                <div>
                  <p className="font-medium">{t("vmOps.extensions.guestUsersTitle")}</p>
                  <p className="font-mono text-muted-foreground">
                    {(inspectQuery.data.users ?? []).map((u) => u.username).join(", ") || "—"}
                  </p>
                </div>
                {inspectQuery.data.guest_time ? (
                  <div>
                    <p className="font-medium">{t("vmOps.extensions.guestTimeTitle")}</p>
                    <p className="font-mono text-muted-foreground">
                      {inspectQuery.data.guest_time.offset_ms} ms
                    </p>
                  </div>
                ) : null}
                {inspectQuery.data.vcpus ? (
                  <div>
                    <p className="font-medium">{t("vmOps.extensions.guestVcpusTitle")}</p>
                    <p className="font-mono text-muted-foreground">
                      online: {inspectQuery.data.vcpus.online ?? "—"}
                      {inspectQuery.data.vcpus.offlinable ? ` (offlinable: ${inspectQuery.data.vcpus.offlinable})` : ""}
                    </p>
                  </div>
                ) : null}
              </div>

              <div className="grid gap-2 sm:grid-cols-2">
                <div>
                  <p className="font-medium">{t("vmOps.extensions.interfacesTitle")}</p>
                  {(inspectQuery.data.interfaces ?? []).map((iface) => (
                    <p key={iface.name} className="font-mono text-muted-foreground">
                      {iface.name}: {(iface.addresses ?? []).map((a) => `${a.addr}/${a.prefix}`).join(", ") || "—"}
                    </p>
                  ))}
                </div>
                <div>
                  <p className="font-medium">{t("vmOps.extensions.filesystemsTitle")}</p>
                  {(inspectQuery.data.filesystems ?? []).map((fs) => (
                    <p key={fs.mountpoint} className="font-mono text-muted-foreground">
                      {fs.mountpoint} ({fs.fs_type})
                    </p>
                  ))}
                </div>
              </div>
            </div>
          ) : null}

          <div className="flex flex-wrap items-end gap-2">
            <Field label={t("vmOps.extensions.guestVcpusTitle")}>
              <Input
                value={vcpuMask}
                onChange={(e) => setVcpuMask(e.target.value)}
                placeholder={t("vmOps.extensions.vcpuMaskPlaceholder")}
                className="w-32 font-mono text-xs"
              />
            </Field>
            <Button
              size="sm"
              variant="outline"
              disabled={!vcpuMask.trim() || toggleVcpuMutation.isPending}
              onClick={() =>
                toggleVcpuMutation.mutate(
                  { cpus: vcpuMask.trim(), online: true },
                  {
                    onSuccess: () => toast({ title: t("vmOps.extensions.vcpuUpdated") }),
                    onError: (e) =>
                      toast({ title: t("vmOps.extensions.vcpuUpdateFailed"), description: e.message, variant: "destructive" }),
                  }
                )
              }
            >
              {t("vmOps.extensions.vcpuOnlineBtn")}
            </Button>
            <Button
              size="sm"
              variant="outline"
              disabled={!vcpuMask.trim() || toggleVcpuMutation.isPending}
              onClick={() =>
                toggleVcpuMutation.mutate(
                  { cpus: vcpuMask.trim(), online: false },
                  {
                    onSuccess: () => toast({ title: t("vmOps.extensions.vcpuUpdated") }),
                    onError: (e) =>
                      toast({ title: t("vmOps.extensions.vcpuUpdateFailed"), description: e.message, variant: "destructive" }),
                  }
                )
              }
            >
              {t("vmOps.extensions.vcpuOfflineBtn")}
            </Button>
          </div>

          <div className="grid gap-3 sm:grid-cols-3">
            <Field label={t("vmOps.extensions.guestUsername")}>
              <Input value={qgaUser} onChange={(e) => setQgaUser(e.target.value)} />
            </Field>
            <Field label={t("vmOps.extensions.vaultSshKey")}>
              <div className="flex gap-1.5">
                <ResourceSelect
                  value={selectedKeyId}
                  onValueChange={setSelectedKeyId}
                  className="bg-card"
                  placeholder={t("vmOps.extensions.chooseVaultKey")}
                  title={t("vmOps.extensions.vaultSshKey")}
                  options={(sshVault.data ?? []).map((k) => ({ value: k.id, label: k.name }))}
                />
                <Button
                  size="sm"
                  variant="outline"
                  disabled={!selectedKeyId || sshInject.isPending}
                  onClick={() =>
                    sshInject.mutate(
                      { username: qgaUser, vault_key_ids: [selectedKeyId], append: true },
                      {
                        onSuccess: () =>
                          toast({
                            title: t("vmOps.extensions.sshKeyInjected"),
                            description: t("vmOps.extensions.sshKeyInjectedDesc", { user: qgaUser }),
                          }),
                        onError: (e) =>
                          toast({ title: t("vmOps.extensions.injectFailed"), description: e.message, variant: "destructive" }),
                      }
                    )
                  }
                >
                  <KeyRound className="size-3.5" aria-hidden="true" />
                </Button>
              </div>
            </Field>
            <Field label={t("vmOps.extensions.resetPassword")}>
              <div className="flex gap-1.5">
                <Input
                  type="password"
                  value={qgaPassword}
                  placeholder={t("vmOps.extensions.newPasswordPlaceholder")}
                  onChange={(e) => setQgaPassword(e.target.value)}
                />
                <Button
                  size="sm"
                  variant="outline"
                  disabled={!qgaPassword || passwordSet.isPending}
                  onClick={() =>
                    passwordSet.mutate(
                      { username: qgaUser, password: qgaPassword },
                      {
                        onSuccess: () => {
                          setQgaPassword("");
                          toast({
                            title: t("vmOps.extensions.passwordUpdated"),
                            description: t("vmOps.extensions.passwordUpdatedDesc", { user: qgaUser }),
                          });
                        },
                        onError: (e) =>
                          toast({ title: t("vmOps.extensions.resetFailed"), description: e.message, variant: "destructive" }),
                      }
                    )
                  }
                >
                  {t("vmOps.extensions.setButton")}
                </Button>
              </div>
            </Field>
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-3">
          <div className="flex items-center justify-between gap-2">
            <div>
              <CardTitle className="flex items-center gap-2 text-base">
                <Cpu className="size-4 text-primary" aria-hidden="true" />
                {t("vmOps.extensions.passthroughTitle")}
              </CardTitle>
              <CardDescription>{t("vmOps.extensions.passthroughDesc")}</CardDescription>
            </div>
            <Button
              size="sm"
              variant="outline"
              disabled={syncDevices.isPending}
              onClick={() =>
                syncDevices.mutate(undefined, {
                  onSuccess: (rows) =>
                    toast({
                      title: t("vmOps.extensions.hostDevicesSynced"),
                      description: t("vmOps.extensions.hostDevicesSyncedDesc", { count: rows.length }),
                    }),
                  onError: (e) =>
                    toast({ title: t("vmOps.extensions.syncFailed"), description: e.message, variant: "destructive" }),
                })
              }
            >
              <Usb className="size-3.5" aria-hidden="true" />
              {t("vmOps.extensions.scanHostButton")}
            </Button>
          </div>
        </CardHeader>
        <CardContent className="space-y-2">
          {hostDevices.length === 0 ? (
            <p className="text-xs text-muted-foreground">{t("vmOps.extensions.noHostDevices")}</p>
          ) : (
            hostDevices.map((dev) => {
              const attachedToMe = dev.vm_id === vm.id;
              const busy = dev.vm_id !== null && !attachedToMe;
              return (
                <div key={dev.id} className="flex items-center justify-between gap-2 rounded-lg border px-3 py-2 text-xs">
                  <div>
                    <p className="font-medium">
                      {dev.device_name} <Badge variant="outline">{dev.capability}</Badge>
                    </p>
                    <p className="text-muted-foreground">
                      {dev.vendor_name ?? dev.vendor_id ?? "—"} · {dev.product_name ?? dev.product_id ?? "—"}
                      {dev.iommu_group != null ? t("vmOps.extensions.iommuGroupSuffix", { group: dev.iommu_group }) : ""}
                    </p>
                  </div>
                  {attachedToMe ? (
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={detachDevice.isPending}
                      onClick={() => detachDevice.mutate({ device_id: dev.id, reattach_host_driver: true })}
                    >
                      {t("vmOps.extensions.detachButton")}
                    </Button>
                  ) : (
                    <Button
                      size="sm"
                      disabled={busy || attachDevice.isPending}
                      onClick={() => attachDevice.mutate({ device_id: dev.id, driver_name: "vfio", detach_host_driver: true })}
                    >
                      {busy ? t("vmOps.extensions.reservedButton") : t("vmOps.extensions.attachButton")}
                    </Button>
                  )}
                </div>
              );
            })
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="pb-3">
          <CardTitle className="flex items-center gap-2 text-base">
            <Shield className="size-4 text-primary" aria-hidden="true" />
            {t("vmOps.extensions.nicSgTitle")}
          </CardTitle>
          <CardDescription>{t("vmOps.extensions.nicSgDesc")}</CardDescription>
        </CardHeader>
        <CardContent className="space-y-2">
          {(nicsQuery.data ?? []).length === 0 ? (
            <p className="text-xs text-muted-foreground">{t("vmOps.extensions.noManagedNics")}</p>
          ) : (
            (nicsQuery.data ?? []).map((nic) => (
              <div key={nic.port_id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border px-3 py-2 text-xs">
                <div>
                  <p className="font-mono font-medium">
                    {t("vmOps.extensions.slotMac", { slot: nic.slot, mac: nic.mac })}
                  </p>
                  <p className="text-muted-foreground">
                    {t("vmOps.extensions.activeFilter", {
                      filter: nic.security_group_name ?? t("vmOps.extensions.noFilter"),
                    })}
                  </p>
                </div>
                <ResourceSelect
                  value={nic.security_group_name ?? "__none__"}
                  onValueChange={(value) =>
                    bindNic.mutate(
                      { mac: nic.mac, security_group_name: value === "__none__" ? null : value, live: true },
                      {
                        onSuccess: () =>
                          toast({
                            title: t("vmOps.extensions.nicSecurityUpdated"),
                            description: t("vmOps.extensions.nicSecurityUpdatedDesc", { mac: nic.mac }),
                          }),
                        onError: (e) =>
                          toast({ title: t("vmOps.extensions.failedTitle"), description: e.message, variant: "destructive" }),
                      }
                    )
                  }
                  className="w-44 bg-card"
                  options={[
                    { value: "__none__", label: t("vmOps.extensions.noSecurityGroup") },
                    ...(secGroupsQuery.data ?? []).map((sg) => ({ value: sg.name, label: sg.name })),
                  ]}
                />
              </div>
            ))
          )}
        </CardContent>
      </Card>
    </div>
  );
}
