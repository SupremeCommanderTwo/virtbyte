"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import {
  Boxes,
  ChevronDown,
  Cpu,
  HardDrive,
  KeyRound,
  Loader2,
  MoreHorizontal,
  Network,
  Plus,
  RotateCcw,
  Server,
  ShieldX,
  Wrench,
} from "lucide-react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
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
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";

import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Textarea } from "@/components/ui/textarea";
import { useToast } from "@/hooks/use-toast";
import { useClusters } from "@/queries/clusters";
import {
  useFailHeldTask,
  useHeldTasks,
  useInfiniteNodes,
  useNode,
  useOperatorRetryTask,
  useRegisterNode,
  useReplaceNodeCertificate,
  useSetMaintenance,
} from "@/queries/nodes";
import { CopyButton } from "../copy-button";
import { QueryErrorState } from "@/components/virtbyte/query-error-state";
import { EmptyState } from "../empty-state";
import { Field, ReviewGroup, ReviewRow } from "../form-bits";
import { FreeSpace } from "../free-space";
import { useI18n } from "../i18n-provider";
import { NodeLifecycleCard } from "../node-lifecycle-card";
import { SectionHeader } from "../section-header";
import { StatusBadge } from "../status-badge";
import type { SectionId } from "../types";

type NodeFeatureKind = "summary" | "lifecycle" | "disks-nics" | "hypervisor";

export function NodesSection({ onNavigate }: { onNavigate: (section: SectionId) => void }) {
  const { t, formatAbsolute, formatAge, formatBytes } = useI18n();
  const clustersQuery = useClusters();
  const heldQuery = useHeldTasks();
  const [clusterId, setClusterId] = React.useState("all");
  const [selectedNodeId, setSelectedNodeId] = React.useState<string | null>(null);
  const [detailFeature, setDetailFeature] = React.useState<NodeFeatureKind>("summary");
  const [registerOpen, setRegisterOpen] = React.useState(false);
  const [heldOpen, setHeldOpen] = React.useState(false);

  const nodesQuery = useInfiniteNodes(clusterId === "all" ? undefined : clusterId);
  const clusters = clustersQuery.data ?? [];
  const heldTasks = heldQuery.data ?? [];
  const nodes = React.useMemo(
    () => nodesQuery.data?.pages.flatMap((page) => page.items) ?? [],
    [nodesQuery.data]
  );

  const openNodeFeature = (nodeId: string, feature: NodeFeatureKind) => {
    setSelectedNodeId(nodeId);
    setDetailFeature(feature);
  };

  return (
    <div className="space-y-5">
      <SectionHeader
        eyebrow={t("sections.eyebrows.platform")}
        title={t("nav.sections.nodes")}
        description={t("sections.descriptions.nodes")}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="outline" onClick={() => onNavigate("clusters")} className="gap-1.5">
              <Boxes className="size-4" aria-hidden="true" />
              {t("platformIdentity.nodes.inviteViaClusters")}
            </Button>
            <Button onClick={() => setRegisterOpen(true)} className="gap-1.5">
              <Plus className="size-4" aria-hidden="true" />
              {t("platformIdentity.nodes.registerNode")}
            </Button>
          </div>
        }
      />

      <Card>
        <CardHeader className="flex flex-col gap-4 border-b pb-4 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <CardTitle>{t("platformIdentity.nodes.enrolledHosts")}</CardTitle>
            <CardDescription>{t("platformIdentity.nodes.nodesReported", { count: nodes.length })}</CardDescription>
          </div>
          {clusters.length > 0 ? (
            <ResourceSelect
              value={clusterId}
              onValueChange={setClusterId}
              className="w-full sm:w-56"
              placeholder={t("platformIdentity.nodes.allClusters")}
              options={[
                { value: "all", label: t("platformIdentity.nodes.allClusters") },
                ...clusters.map((cluster) => ({ value: cluster.id, label: cluster.name })),
              ]}
            />
          ) : null}
        </CardHeader>
        <CardContent className="p-0">
          {nodesQuery.isError && <QueryErrorState query={nodesQuery} />}
          {nodesQuery.isError && nodesQuery.data === undefined ? null : nodesQuery.isLoading ? (
            <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground">
              <Loader2 className="size-4 animate-spin" aria-hidden="true" />
              {t("platformIdentity.nodes.loadingNodes")}
            </div>
          ) : nodes.length === 0 ? (
            <EmptyState
              icon={Server}
              title={t("platformIdentity.nodes.emptyTitle")}
              description={t("platformIdentity.nodes.emptyDesc")}
              action={
                <Button size="sm" onClick={() => onNavigate("clusters")}>
                  {t("platformIdentity.nodes.openClusters")}
                </Button>
              }
            />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">{t("platformIdentity.nodes.colNode")}</TableHead>
                  <TableHead>{t("platformIdentity.nodes.colCluster")}</TableHead>
                  <TableHead>{t("common.status")}</TableHead>
                  <TableHead className="text-right">{t("platformIdentity.nodes.colCapacity")}</TableHead>
                  <TableHead className="text-right">{t("platformIdentity.nodes.colVms")}</TableHead>
                  <TableHead>{t("platformIdentity.nodes.colLastSeen")}</TableHead>
                  <TableHead className="pr-6 text-right">{t("platformIdentity.nodes.colInspect")}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {nodes.map((node) => (
                  <TableRow key={node.id} data-state={node.id === selectedNodeId ? "selected" : undefined}>
                    <TableCell className="pl-6">
                      <div className="space-y-0.5">
                        <div className="flex items-center gap-1.5">
                          <Server className="size-4 shrink-0 text-primary" aria-hidden="true" />
                          <button
                            type="button"
                            onClick={() => openNodeFeature(node.id, "summary")}
                            className="cursor-pointer font-medium text-foreground hover:text-primary hover:underline underline-offset-4"
                          >
                            {node.name}
                          </button>
                          <CopyButton
                            value={node.id}
                            label={t("platformIdentity.nodes.copyNodeUuid", { id: node.id })}
                          />
                        </div>
                        <p className="font-mono text-[11px] text-muted-foreground">
                          {node.hostname ?? t("platformIdentity.nodes.hostnamePending")}
                        </p>
                      </div>
                    </TableCell>
                    <TableCell className="text-muted-foreground">{node.cluster_name}</TableCell>
                    <TableCell>
                      <div className="flex flex-wrap items-center gap-1.5">
                        <StatusBadge status={node.status} />
                        {node.maintenance ? <StatusBadge status="maintenance" /> : null}
                      </div>
                    </TableCell>
                    <TableCell className="text-right font-mono text-xs tabular-nums text-muted-foreground">
                      {node.logical_cpus != null
                        ? t("platformIdentity.nodes.cpusCount", { count: node.logical_cpus })
                        : "—"}{" "}
                      · {formatBytes(node.memory_total_bytes)}
                    </TableCell>
                    <TableCell className="text-right font-mono text-xs tabular-nums text-muted-foreground">
                      {node.vm_count ?? "—"}
                    </TableCell>
                    <TableCell
                      className="text-xs text-muted-foreground"
                      title={formatAbsolute(node.last_seen_at_unix_ms)}
                    >
                      {formatAge(node.last_seen_at_unix_ms)}
                    </TableCell>
                    <TableCell className="pr-6 text-right">
                      <DropdownMenu>
                        <DropdownMenuTrigger asChild>
                          <Button variant="outline" size="sm" className="gap-1.5">
                            <MoreHorizontal className="size-3.5" aria-hidden="true" />
                            {t("platformIdentity.nodes.manage")}
                            <ChevronDown className="size-3 text-muted-foreground" aria-hidden="true" />
                          </Button>
                        </DropdownMenuTrigger>
                        <DropdownMenuContent align="end" className="w-52">
                          <DropdownMenuItem onSelect={() => openNodeFeature(node.id, "summary")}>
                            <Cpu className="size-3.5" aria-hidden="true" />
                            {t("platformIdentity.nodes.menuTelemetry")}
                          </DropdownMenuItem>
                          <DropdownMenuItem onSelect={() => openNodeFeature(node.id, "lifecycle")}>
                            <KeyRound className="size-3.5" aria-hidden="true" />
                            {t("platformIdentity.nodes.menuLifecycle")}
                          </DropdownMenuItem>
                          <DropdownMenuItem onSelect={() => openNodeFeature(node.id, "disks-nics")}>
                            <HardDrive className="size-3.5" aria-hidden="true" />
                            {t("platformIdentity.nodes.menuDisksNics")}
                          </DropdownMenuItem>
                          <DropdownMenuItem onSelect={() => openNodeFeature(node.id, "hypervisor")}>
                            <Network className="size-3.5" aria-hidden="true" />
                            {t("platformIdentity.nodes.menuHypervisor")}
                          </DropdownMenuItem>
                        </DropdownMenuContent>
                      </DropdownMenu>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
          {nodesQuery.hasNextPage ? (
            <div className="flex justify-center border-t py-4">
              <Button
                variant="outline"
                size="sm"
                onClick={() => nodesQuery.fetchNextPage()}
                disabled={nodesQuery.isFetchingNextPage}
              >
                {nodesQuery.isFetchingNextPage
                  ? t("platformIdentity.nodes.loadingMore")
                  : t("platformIdentity.nodes.loadMoreNodes")}
              </Button>
            </div>
          ) : null}
        </CardContent>
      </Card>

      {heldTasks.length > 0 ? (
        <Alert>
          <AlertTitle className="flex flex-wrap items-center justify-between gap-2">
            <span>
              {heldTasks.length === 1
                ? t("platformIdentity.nodes.heldTasksAlertOne", { count: heldTasks.length })
                : t("platformIdentity.nodes.heldTasksAlertMany", { count: heldTasks.length })}
            </span>
            <Button size="sm" variant="outline" onClick={() => setHeldOpen(true)}>
              {t("platformIdentity.nodes.recoverHeldTasks")}
            </Button>
          </AlertTitle>
          <AlertDescription>{t("platformIdentity.nodes.heldTasksDesc")}</AlertDescription>
        </Alert>
      ) : null}

      <RegisterNodeDialog
        open={registerOpen}
        onOpenChange={setRegisterOpen}
        clusters={clusters}
      />

      <NodeDetailSheet
        key={`${selectedNodeId ?? "closed"}-${detailFeature}`}
        nodeId={selectedNodeId}
        feature={detailFeature}
        onClose={() => setSelectedNodeId(null)}
      />

      <HeldTasksSheet open={heldOpen} onOpenChange={setHeldOpen} />
    </div>
  );
}

function NodeDetailSheet({
  nodeId,
  feature,
  onClose,
}: {
  nodeId: string | null;
  feature: NodeFeatureKind;
  onClose: () => void;
}) {
  const { t, formatAge, formatBytes, formatDuration } = useI18n();
  const { toast } = useToast();
  const detailQuery = useNode(nodeId ?? "");
  const setMaintenance = useSetMaintenance(nodeId ?? "");
  const [reason, setReason] = React.useState("");

  if (!nodeId) return null;

  const detail = detailQuery.data;
  const summary = detail?.summary;
  const host = detail?.host;
  const hyp = detail?.hypervisor;

  const handleToggleMaintenance = (enabled: boolean) => {
    if (!summary || setMaintenance.isPending) return;
    setMaintenance.mutate(
      {
        enabled,
        reason: enabled ? reason.trim() || t("platformIdentity.nodes.scheduledMaintenance") : null,
        expectedVersion: summary.configuration_version,
      },
      {
        onSuccess: () => {
          toast({
            title: enabled
              ? t("platformIdentity.nodes.toastMaintEnabled")
              : t("platformIdentity.nodes.toastMaintCleared"),
            description: t("platformIdentity.nodes.toastMaintDesc", { name: summary.name }),
          });
          setReason("");
        },
        onError: (error) =>
          toast({
            variant: "destructive",
            title: t("platformIdentity.nodes.toastMaintErrorTitle"),
            description:
              error instanceof Error ? error.message : t("platformIdentity.nodes.toastMaintErrorDesc"),
          }),
      }
    );
  };

  return (
    <Sheet open={Boolean(nodeId)} onOpenChange={(open) => !open && onClose()}>
      <SheetContent side="right" className="w-full overflow-y-auto sm:max-w-2xl">
        <SheetHeader>
          <div className="flex flex-wrap items-center gap-2">
            <SheetTitle>{summary?.name ?? t("platformIdentity.nodes.nodeDetailsFallback")}</SheetTitle>
            {summary ? <StatusBadge status={summary.status} /> : null}
            {summary?.maintenance ? <StatusBadge status="maintenance" /> : null}
          </div>
          <SheetDescription className="font-mono text-xs">{detail?.endpoint ?? nodeId}</SheetDescription>
        </SheetHeader>

        {detailQuery.isError && <QueryErrorState query={detailQuery} />}
        {detailQuery.isError && !detail ? null : detailQuery.isLoading || !detail || !summary ? (
          <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin" aria-hidden="true" />
            {t("platformIdentity.nodes.loadingTelemetry")}
          </div>
        ) : (
          <div className="space-y-5 p-6">
            {detail.connection_error ? (
              <Alert variant="destructive">
                <AlertTitle>{t("platformIdentity.nodes.connectionError")}</AlertTitle>
                <AlertDescription className="font-mono text-xs">{detail.connection_error}</AlertDescription>
              </Alert>
            ) : null}

            {feature === "summary" ? (
              <div className="space-y-5">
                <div className="space-y-3 rounded-xl border bg-card p-5">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <Wrench className="size-4 text-muted-foreground" aria-hidden="true" />
                      <span className="text-sm font-medium">{t("platformIdentity.nodes.maintenanceMode")}</span>
                    </div>
                    <Badge variant="outline" className="font-mono text-[11px]">
                      {t("platformIdentity.nodes.cfgVersion", { version: summary.configuration_version })}
                    </Badge>
                  </div>
                  {summary.maintenance ? (
                    <div className="space-y-3">
                      <p className="text-xs text-muted-foreground">
                        {t("platformIdentity.nodes.activeReason")}{" "}
                        <span className="text-foreground">{summary.maintenance_reason ?? "—"}</span>
                      </p>
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={setMaintenance.isPending}
                        onClick={() => handleToggleMaintenance(false)}
                      >
                        {t("platformIdentity.nodes.exitMaintenance")}
                      </Button>
                    </div>
                  ) : (
                    <div className="space-y-3">
                      <Field label={t("platformIdentity.nodes.reasonLabel")} htmlFor="maint-reason">
                        <Input
                          id="maint-reason"
                          value={reason}
                          onChange={(e) => setReason(e.target.value)}
                          placeholder={t("platformIdentity.nodes.reasonPlaceholder")}
                        />
                      </Field>
                      <Button
                        variant="secondary"
                        size="sm"
                        disabled={setMaintenance.isPending}
                        onClick={() => handleToggleMaintenance(true)}
                      >
                        {t("platformIdentity.nodes.enterMaintenance")}
                      </Button>
                    </div>
                  )}
                </div>

                <ReviewGroup
                  title={
                    detail.host_stale
                      ? t("platformIdentity.nodes.hostTelemetryStale")
                      : t("platformIdentity.nodes.hostTelemetry")
                  }
                >
                  {host ? (
                    <>
                      <ReviewRow
                        label={t("platformIdentity.nodes.hostname")}
                        value={<span className="font-mono">{host.hostname}</span>}
                      />
                      <ReviewRow
                        label={t("platformIdentity.nodes.osKernel")}
                        value={`${host.os} · ${host.kernel}`}
                      />
                      <ReviewRow
                        label={t("platformIdentity.nodes.architecture")}
                        value={<span className="font-mono">{host.architecture}</span>}
                      />
                      <ReviewRow label={t("platformIdentity.nodes.cpuModel")} value={host.cpu_model} />
                      <ReviewRow
                        label={t("platformIdentity.nodes.coresThreads")}
                        value={t("platformIdentity.nodes.coresValue", {
                          physical: host.physical_cores ?? "—",
                          logical: host.logical_cpus,
                          usage: host.cpu_usage_percent != null ? ` (${host.cpu_usage_percent.toFixed(1)}%)` : "",
                        })}
                      />
                      <ReviewRow
                        label={t("platformIdentity.nodes.memoryFree")}
                        value={t("platformIdentity.nodes.memoryOf", {
                          free: formatBytes(host.memory_available_bytes),
                          total: formatBytes(host.memory_total_bytes),
                        })}
                      />
                      <ReviewRow
                        label={t("platformIdentity.nodes.uptime")}
                        value={formatDuration(host.uptime_seconds)}
                      />
                      <ReviewRow
                        label={t("platformIdentity.nodes.kvmDevice")}
                        value={
                          host.kvm_present
                            ? host.kvm_accessible
                              ? t("platformIdentity.nodes.kvmPresentAccessible")
                              : t("platformIdentity.nodes.kvmPresentPermission")
                            : t("platformIdentity.nodes.kvmMissing")
                        }
                      />
                      <ReviewRow
                        label={t("platformIdentity.nodes.reported")}
                        value={formatAge(detail.host_received_at_unix_ms)}
                      />
                    </>
                  ) : (
                    <ReviewRow
                      label={t("common.status")}
                      value={detail.host_error ?? t("platformIdentity.nodes.noHostObs")}
                    />
                  )}
                </ReviewGroup>
              </div>
            ) : null}

            {feature === "lifecycle" ? (
              <div className="space-y-5">
                <ReplaceCertificateCard
                  nodeId={nodeId}
                  version={summary.configuration_version}
                  revoked={summary.status === "revoked"}
                />

                <NodeLifecycleCard
                  nodeId={nodeId}
                  maintenance={summary.maintenance}
                  configurationVersion={summary.configuration_version}
                />
              </div>
            ) : null}

            {feature === "disks-nics" ? (
              <div className="space-y-5">
                <Card>
                  <CardHeader className="border-b pb-4">
                    <CardTitle>{t("platformIdentity.nodes.filesystemsTitle")}</CardTitle>
                    <CardDescription>{t("platformIdentity.nodes.filesystemsDesc")}</CardDescription>
                  </CardHeader>
                  <CardContent className="p-0">
                    {!host || host.filesystems.length === 0 ? (
                      <p className="px-6 py-4 text-xs text-muted-foreground">
                        {t("platformIdentity.nodes.noFilesystems")}
                      </p>
                    ) : (
                      <Table>
                        <TableHeader>
                          <TableRow>
                            <TableHead className="pl-6">{t("platformIdentity.nodes.colMount")}</TableHead>
                            <TableHead className="pr-6">{t("platformIdentity.nodes.colFreeSpace")}</TableHead>
                          </TableRow>
                        </TableHeader>
                        <TableBody>
                          {host.filesystems.map((fs) => (
                            <TableRow key={fs.mount_point}>
                              <TableCell className="pl-6 font-mono text-xs">{fs.mount_point}</TableCell>
                              <TableCell className="pr-6">
                                <FreeSpace
                                  freeBytes={fs.available_bytes}
                                  capacityBytes={fs.total_bytes}
                                  healthy={!detail.host_stale}
                                />
                              </TableCell>
                            </TableRow>
                          ))}
                        </TableBody>
                      </Table>
                    )}
                  </CardContent>
                </Card>

                <Card>
                  <CardHeader className="border-b pb-4">
                    <CardTitle>{t("platformIdentity.nodes.interfacesTitle")}</CardTitle>
                    <CardDescription>{t("platformIdentity.nodes.interfacesDesc")}</CardDescription>
                  </CardHeader>
                  <CardContent className="p-0">
                    {!host || host.interfaces.length === 0 ? (
                      <p className="px-6 py-4 text-xs text-muted-foreground">
                        {t("platformIdentity.nodes.noInterfaces")}
                      </p>
                    ) : (
                      <Table>
                        <TableHeader>
                          <TableRow>
                            <TableHead className="pl-6">{t("platformIdentity.nodes.colInterface")}</TableHead>
                            <TableHead>{t("platformIdentity.nodes.colRx")}</TableHead>
                            <TableHead className="pr-6 text-right">{t("platformIdentity.nodes.colTx")}</TableHead>
                          </TableRow>
                        </TableHeader>
                        <TableBody>
                          {host.interfaces.map((iface) => (
                            <TableRow key={iface.name}>
                              <TableCell className="pl-6 font-mono text-xs">{iface.name}</TableCell>
                              <TableCell className="tabular-nums text-xs text-muted-foreground">
                                {formatBytes(iface.received_bytes)}
                              </TableCell>
                              <TableCell className="pr-6 text-right tabular-nums text-xs text-muted-foreground">
                                {formatBytes(iface.transmitted_bytes)}
                              </TableCell>
                            </TableRow>
                          ))}
                        </TableBody>
                      </Table>
                    )}
                  </CardContent>
                </Card>
              </div>
            ) : null}

            {feature === "hypervisor" ? (
              <div className="space-y-5">
                {hyp?.storage_error ? (
                  <Alert variant="destructive">
                    <AlertTitle>{t("platformIdentity.nodes.storageProbeError")}</AlertTitle>
                    <AlertDescription className="font-mono text-xs">{hyp.storage_error}</AlertDescription>
                  </Alert>
                ) : null}
                {hyp?.network_error ? (
                  <Alert variant="destructive">
                    <AlertTitle>{t("platformIdentity.nodes.networkProbeError")}</AlertTitle>
                    <AlertDescription className="font-mono text-xs">{hyp.network_error}</AlertDescription>
                  </Alert>
                ) : null}

                <ReviewGroup
                  title={
                    detail.hypervisor_stale
                      ? t("platformIdentity.nodes.libvirtHypervisorStale")
                      : t("platformIdentity.nodes.libvirtHypervisor")
                  }
                >
                  {hyp ? (
                    <>
                      <ReviewRow
                        label={t("platformIdentity.nodes.driver")}
                        value={<span className="font-mono">{hyp.driver}</span>}
                      />
                      <ReviewRow
                        label={t("platformIdentity.nodes.libvirtVersion")}
                        value={<span className="font-mono">{hyp.libvirt_version}</span>}
                      />
                      <ReviewRow
                        label={t("platformIdentity.nodes.hypervisorVersion")}
                        value={<span className="font-mono">{hyp.hypervisor_version}</span>}
                      />
                      <ReviewRow
                        label={t("platformIdentity.nodes.kvmSupported")}
                        value={
                          hyp.kvm_supported == null
                            ? t("common.unknown")
                            : hyp.kvm_supported
                              ? t("common.yes")
                              : t("common.no")
                        }
                      />
                      <ReviewRow
                        label={t("platformIdentity.nodes.reported")}
                        value={formatAge(detail.hypervisor_received_at_unix_ms)}
                      />
                    </>
                  ) : (
                    <ReviewRow
                      label={t("common.status")}
                      value={detail.hypervisor_error ?? t("platformIdentity.nodes.noHypervisorObs")}
                    />
                  )}
                </ReviewGroup>

                {hyp && hyp.vms.length > 0 ? (
                  <Card>
                    <CardHeader className="border-b pb-4">
                      <CardTitle>{t("platformIdentity.nodes.observedGuests", { count: hyp.vms.length })}</CardTitle>
                    </CardHeader>
                    <CardContent className="p-0">
                      <Table>
                        <TableHeader>
                          <TableRow>
                            <TableHead className="pl-6">{t("common.name")}</TableHead>
                            <TableHead>{t("platformIdentity.nodes.colSize")}</TableHead>
                            <TableHead className="pr-6 text-right">{t("platformIdentity.nodes.colState")}</TableHead>
                          </TableRow>
                        </TableHeader>
                        <TableBody>
                          {hyp.vms.map((vm) => (
                            <TableRow key={vm.uuid}>
                              <TableCell className="pl-6 font-medium">{vm.name}</TableCell>
                              <TableCell className="tabular-nums text-xs text-muted-foreground">
                                {vm.vcpus} {t("units.vcpu")} · {formatBytes(vm.memory_bytes)}
                              </TableCell>
                              <TableCell className="pr-6 text-right">
                                <StatusBadge status={vm.state} />
                              </TableCell>
                            </TableRow>
                          ))}
                        </TableBody>
                      </Table>
                    </CardContent>
                  </Card>
                ) : null}

                {hyp && (hyp.storage_pools?.length ?? 0) > 0 ? (
                  <Card>
                    <CardHeader className="border-b pb-4">
                      <CardTitle>
                        {t("platformIdentity.nodes.observedPools", { count: hyp.storage_pools?.length ?? 0 })}
                      </CardTitle>
                    </CardHeader>
                    <CardContent className="p-0">
                      <Table>
                        <TableHeader>
                          <TableRow>
                            <TableHead className="pl-6">{t("platformIdentity.nodes.colPool")}</TableHead>
                            <TableHead>{t("platformIdentity.nodes.colType")}</TableHead>
                            <TableHead>{t("platformIdentity.nodes.colState")}</TableHead>
                            <TableHead className="pr-6">{t("platformIdentity.nodes.colFreeSpace")}</TableHead>
                          </TableRow>
                        </TableHeader>
                        <TableBody>
                          {(hyp.storage_pools ?? []).map((pool) => (
                            <TableRow key={pool.uuid}>
                              <TableCell className="pl-6 font-medium">{pool.name}</TableCell>
                              <TableCell className="font-mono text-xs text-muted-foreground">{pool.type}</TableCell>
                              <TableCell>
                                <StatusBadge status={pool.state} />
                              </TableCell>
                              <TableCell className="pr-6">
                                <FreeSpace
                                  freeBytes={pool.available_bytes}
                                  capacityBytes={pool.capacity_bytes}
                                  healthy={pool.state === "running" && !detail.hypervisor_stale}
                                  compact
                                />
                              </TableCell>
                            </TableRow>
                          ))}
                        </TableBody>
                      </Table>
                    </CardContent>
                  </Card>
                ) : null}

                {hyp && (hyp.networks?.length ?? 0) > 0 ? (
                  <Card>
                    <CardHeader className="border-b pb-4">
                      <CardTitle>
                        {t("platformIdentity.nodes.observedNetworks", { count: hyp.networks?.length ?? 0 })}
                      </CardTitle>
                    </CardHeader>
                    <CardContent className="p-0">
                      <Table>
                        <TableHeader>
                          <TableRow>
                            <TableHead className="pl-6">{t("platformIdentity.nodes.colNetwork")}</TableHead>
                            <TableHead>{t("platformIdentity.nodes.colBridgeMode")}</TableHead>
                            <TableHead className="pr-6 text-right">{t("platformIdentity.nodes.colState")}</TableHead>
                          </TableRow>
                        </TableHeader>
                        <TableBody>
                          {(hyp.networks ?? []).map((net) => (
                            <TableRow key={net.uuid}>
                              <TableCell className="pl-6 font-medium">{net.name}</TableCell>
                              <TableCell className="font-mono text-xs text-muted-foreground">
                                {[net.bridge, net.forward_mode].filter(Boolean).join(" · ") ||
                                  t("platformIdentity.nodes.isolated")}
                              </TableCell>
                              <TableCell className="pr-6 text-right">
                                <StatusBadge status={net.active ? "active" : "inactive"} />
                              </TableCell>
                            </TableRow>
                          ))}
                        </TableBody>
                      </Table>
                    </CardContent>
                  </Card>
                ) : null}
              </div>
            ) : null}
          </div>
        )}
      </SheetContent>
    </Sheet>
  );
}

function HeldTasksSheet({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const { t } = useI18n();
  const { toast } = useToast();
  const heldQuery = useHeldTasks();
  const retryTask = useOperatorRetryTask();
  const failTask = useFailHeldTask();
  const [reasonByTask, setReasonByTask] = React.useState<Record<string, string>>({});

  const tasks = heldQuery.data ?? [];

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent side="right" className="w-full overflow-y-auto sm:max-w-3xl">
        <SheetHeader>
          <SheetTitle>{t("platformIdentity.nodes.heldSheetTitle", { count: tasks.length })}</SheetTitle>
          <SheetDescription>{t("platformIdentity.nodes.heldTasksDesc")}</SheetDescription>
        </SheetHeader>
        <div className="p-0">
          {tasks.length === 0 ? (
            <EmptyState
              icon={RotateCcw}
              title={t("platformIdentity.nodes.noHeldTasksTitle")}
              description={t("platformIdentity.nodes.noHeldTasksDesc")}
            />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">{t("platformIdentity.nodes.colTask")}</TableHead>
                  <TableHead>{t("platformIdentity.nodes.colVm")}</TableHead>
                  <TableHead>{t("platformIdentity.nodes.colError")}</TableHead>
                  <TableHead>{t("platformIdentity.nodes.colOperatorReason")}</TableHead>
                  <TableHead className="pr-6 text-right">{t("common.actions")}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {tasks.map((task) => {
                  const reason = reasonByTask[task.id] ?? "";
                  return (
                    <TableRow key={task.id}>
                      <TableCell className="pl-6">
                        <div className="space-y-0.5">
                          <span className="font-mono text-xs">{task.kind}</span>
                          <p className="font-mono text-[11px] text-muted-foreground">{task.id.slice(0, 8)}</p>
                        </div>
                      </TableCell>
                      <TableCell className="font-mono text-xs text-muted-foreground">{task.vm_id.slice(0, 8)}</TableCell>
                      <TableCell className="max-w-xs truncate text-xs text-muted-foreground" title={task.last_error ?? ""}>
                        {task.last_error ?? t("platformIdentity.nodes.heldFallback")}
                      </TableCell>
                      <TableCell>
                        <Input
                          value={reason}
                          onChange={(e) => setReasonByTask((prev) => ({ ...prev, [task.id]: e.target.value }))}
                          placeholder={t("platformIdentity.nodes.operatorReasonPlaceholder")}
                          className="h-8 min-w-44 text-xs"
                        />
                      </TableCell>
                      <TableCell className="pr-6 text-right">
                        <div className="inline-flex items-center gap-1.5">
                          <Button
                            size="sm"
                            variant="outline"
                            disabled={!reason.trim() || retryTask.isPending}
                            onClick={() =>
                              retryTask.mutate(
                                { taskId: task.id, reason: reason.trim() },
                                {
                                  onSuccess: () => toast({ title: t("platformIdentity.nodes.toastRetrySuccess") }),
                                  onError: (err) =>
                                    toast({
                                      variant: "destructive",
                                      title: t("platformIdentity.nodes.toastRetryErrorTitle"),
                                      description:
                                        err instanceof Error
                                          ? err.message
                                          : t("platformIdentity.nodes.toastRetryErrorDesc"),
                                    }),
                                }
                              )
                            }
                            className="gap-1"
                          >
                            <RotateCcw className="size-3.5" aria-hidden="true" />
                            {t("common.retry")}
                          </Button>
                          <Button
                            size="sm"
                            variant="destructive"
                            disabled={!reason.trim() || failTask.isPending}
                            onClick={() =>
                              failTask.mutate(
                                { taskId: task.id, reason: reason.trim() },
                                {
                                  onSuccess: () => toast({ title: t("platformIdentity.nodes.toastRetireSuccess") }),
                                  onError: (err) =>
                                    toast({
                                      variant: "destructive",
                                      title: t("platformIdentity.nodes.toastRetireErrorTitle"),
                                      description:
                                        err instanceof Error
                                          ? err.message
                                          : t("platformIdentity.nodes.toastRetireErrorDesc"),
                                    }),
                                }
                              )
                            }
                            className="gap-1"
                          >
                            <ShieldX className="size-3.5" aria-hidden="true" />
                            {t("platformIdentity.nodes.retire")}
                          </Button>
                        </div>
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          )}
        </div>
      </SheetContent>
    </Sheet>
  );
}

function ReplaceCertificateCard({
  nodeId,
  version,
  revoked,
}: {
  nodeId: string;
  version: number;
  revoked: boolean;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const replaceCert = useReplaceNodeCertificate(nodeId);
  const [pin, setPin] = React.useState("");
  const [pem, setPem] = React.useState("");

  if (revoked) return null;

  return (
    <form
      className="space-y-3 rounded-xl border bg-card p-5"
      onSubmit={(e) => {
        e.preventDefault();
        replaceCert.mutate(
          {
            expectedVersion: version,
            certificatePem: pem.trim() || null,
            certificateSha256: pin.trim() || null,
          },
          {
            onSuccess: () => {
              toast({ title: t("platformIdentity.nodes.toastCertUpdated") });
              setPin("");
              setPem("");
            },
            onError: (err) =>
              toast({
                variant: "destructive",
                title: t("platformIdentity.nodes.toastCertErrorTitle"),
                description:
                  err instanceof Error ? err.message : t("platformIdentity.nodes.toastCertErrorDesc"),
              }),
          }
        );
      }}
    >
      <div className="flex items-center gap-2">
        <KeyRound className="size-4 text-muted-foreground" aria-hidden="true" />
        <span className="text-sm font-medium">{t("platformIdentity.nodes.rotateCertTitle")}</span>
      </div>
      <Field label={t("platformIdentity.nodes.newPinLabel")} htmlFor="cert-pin">
        <Input
          id="cert-pin"
          value={pin}
          onChange={(e) => setPin(e.target.value)}
          placeholder="sha256:…"
          className="font-mono text-xs"
        />
      </Field>
      <Field label={t("platformIdentity.nodes.orPemLabel")} htmlFor="cert-pem">
        <Textarea
          id="cert-pem"
          value={pem}
          onChange={(e) => setPem(e.target.value)}
          placeholder="-----BEGIN CERTIFICATE-----"
          rows={3}
          className="font-mono text-xs"
        />
      </Field>
      <Button type="submit" variant="outline" size="sm" disabled={(!pin.trim() && !pem.trim()) || replaceCert.isPending}>
        {replaceCert.isPending ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : null}
        {t("platformIdentity.nodes.updateCertPin")}
      </Button>
    </form>
  );
}

function RegisterNodeDialog({
  open,
  onOpenChange,
  clusters,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  clusters: Array<{ id: string; name: string }>;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const registerNode = useRegisterNode();
  const [clusterId, setClusterId] = React.useState("");
  const selectedClusterId = clusterId || clusters[0]?.id || "";
  const [name, setName] = React.useState("");
  const [endpoint, setEndpoint] = React.useState("https://");
  const [pin, setPin] = React.useState("");
  const [pem, setPem] = React.useState("");

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{t("platformIdentity.nodes.registerTitle")}</DialogTitle>
          <DialogDescription>{t("platformIdentity.nodes.registerDesc")}</DialogDescription>
        </DialogHeader>
        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            registerNode.mutate(
              {
                clusterId: selectedClusterId,
                name: name.trim(),
                agentEndpoint: endpoint.trim(),
                certificatePem: pem.trim() || null,
                certificateSha256: pin.trim() || null,
              },
              {
                onSuccess: (created) => {
                  toast({
                    title: t("platformIdentity.nodes.toastNodeRegistered"),
                    description: created.summary.name,
                  });
                  setName("");
                  setEndpoint("https://");
                  setPin("");
                  setPem("");
                  onOpenChange(false);
                },
                onError: (err) =>
                  toast({
                    variant: "destructive",
                    title: t("platformIdentity.nodes.toastRegisterErrorTitle"),
                    description:
                      err instanceof Error ? err.message : t("platformIdentity.nodes.toastRegisterErrorDesc"),
                  }),
              }
            );
          }}
        >
          <Field label={t("platformIdentity.nodes.clusterLabel")} required>
            <ResourceSelect
              value={selectedClusterId}
              onValueChange={setClusterId}
              placeholder={t("platformIdentity.nodes.chooseCluster")}
              title={t("platformIdentity.nodes.clusterLabel")}
              options={clusters.map((cluster) => ({ value: cluster.id, label: cluster.name }))}
            />
          </Field>
          <Field label={t("platformIdentity.nodes.nodeNameLabel")} htmlFor="reg-node-name" required>
            <Input
              id="reg-node-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={t("platformIdentity.nodes.nodeNamePlaceholder")}
            />
          </Field>
          <Field label={t("platformIdentity.nodes.agentEndpointLabel")} htmlFor="reg-node-endpoint" required>
            <Input
              id="reg-node-endpoint"
              value={endpoint}
              onChange={(e) => setEndpoint(e.target.value)}
              placeholder={t("platformIdentity.nodes.agentEndpointPlaceholder")}
              className="font-mono text-xs"
            />
          </Field>
          <Field label={t("platformIdentity.nodes.shaPinLabel")} htmlFor="reg-node-pin">
            <Input
              id="reg-node-pin"
              value={pin}
              onChange={(e) => setPin(e.target.value)}
              placeholder="sha256:…"
              className="font-mono text-xs"
            />
          </Field>
          <Field label={t("platformIdentity.nodes.orPemLabel")} htmlFor="reg-node-pem">
            <Textarea
              id="reg-node-pem"
              value={pem}
              onChange={(e) => setPem(e.target.value)}
              placeholder="-----BEGIN CERTIFICATE-----"
              rows={3}
              className="font-mono text-xs"
            />
          </Field>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              {t("common.cancel")}
            </Button>
            <Button
              type="submit"
              disabled={!selectedClusterId || !name.trim() || (!pin.trim() && !pem.trim()) || registerNode.isPending}
            >
              {registerNode.isPending ? <Loader2 className="size-4 animate-spin" aria-hidden="true" /> : null}
              {t("platformIdentity.nodes.registerNode")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
