"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import {
  AlertTriangle,
  CloudUpload,
  Copy,
  Disc3,
  Download,
  Eraser,
  FolderOpen,
  HardDrive,
  Loader2,
  PackagePlus,
  Plus,
  Scaling,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import type { Cluster, CreateStoragePoolRequest, NodeSummary, PoolItem, StorageSourceEntry } from "@/api/types";
import { QueryErrorState } from "./query-error-state";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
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
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useToast } from "@/hooks/use-toast";
import type { UploadProgress } from "@/queries/images";
import { usePools } from "@/queries/storage";
import { useDiscoverStorageSources } from "@/queries/storage-clusters";
import {
  poolVolumeDownloadUrl,
  useClonePoolVolume,
  useCreatePoolVolume,
  useCreateStoragePolicy,
  useCreateStoragePool,
  useDeleteIso,
  useDeletePoolVolume,
  useDeleteStoragePolicy,
  useDeleteStoragePool,
  useImportOva,
  useImageStorageStatus,
  useIsos,
  usePoolVolumes,
  usePullIsoFromUrl,
  usePullPoolVolumeFromUrl,
  useRefreshStoragePool,
  useResizePoolVolume,
  useStoragePolicies,
  useUploadIso,
  useUploadPoolVolume,
} from "@/queries/storage-ops";
import { PolicyComplianceCard } from "./datastore-clusters-panel";
import { EmptyState } from "./empty-state";
import { Field } from "./form-bits";
import { imageStorageToastAction, ImageStorageNotice } from "./image-storage-notice";
import { useI18n } from "./i18n-provider";
import { SectionHeader } from "./section-header";
import { StatusBadge } from "./status-badge";
import type { SectionId } from "./types";

type PoolKind = "dir" | "netfs" | "iscsi" | "logical";
type NfsVersionOpt = "auto" | "3" | "4" | "4.1" | "4.2";

export function CreateStoragePoolDialog({
  open,
  onOpenChange,
  nodes,
  clusters = [],
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  nodes: NodeSummary[];
  clusters?: Cluster[];
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const createPool = useCreateStoragePool();
  const discoverSources = useDiscoverStorageSources();
  const [nodeId, setNodeId] = React.useState("");
  const [clusterId, setClusterId] = React.useState("");
  const [sharedCluster, setSharedCluster] = React.useState(false);
  const [nfsVersion, setNfsVersion] = React.useState<NfsVersionOpt>("auto");
  const [name, setName] = React.useState("");
  const [poolType, setPoolType] = React.useState<PoolKind>("dir");
  const [targetPath, setTargetPath] = React.useState("/var/lib/libvirt/images/pool");
  const [sourceHost, setSourceHost] = React.useState("");
  const [sourcePort, setSourcePort] = React.useState("");
  const [sourcePath, setSourcePath] = React.useState("");
  const [sourceName, setSourceName] = React.useState("");
  const [sourceDevice, setSourceDevice] = React.useState("");
  const [discovered, setDiscovered] = React.useState<StorageSourceEntry[]>([]);

  const effectiveClusterId = clusterId || (clusters[0]?.id ?? "");
  const effectiveNodeId =
    sharedCluster && effectiveClusterId
      ? (nodes.find((n) => n.cluster_id === effectiveClusterId)?.id ?? nodes[0]?.id ?? "")
      : nodeId || (nodes[0]?.id ?? "");
  const effectivePoolType: PoolKind = sharedCluster ? "netfs" : poolType;

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const payload: CreateStoragePoolRequest = {
      node_id: sharedCluster ? null : effectiveNodeId,
      cluster_id: sharedCluster ? effectiveClusterId : null,
      shared: sharedCluster,
      nfs_version: effectivePoolType === "netfs" && nfsVersion !== "auto" ? nfsVersion : null,
      name: name.trim(),
      pool_type: effectivePoolType,
      target_path: targetPath.trim(),
      source_host: effectivePoolType === "netfs" || effectivePoolType === "iscsi" ? sourceHost.trim() || null : null,
      source_port: effectivePoolType === "iscsi" && sourcePort.trim() ? Number(sourcePort) : null,
      source_path: effectivePoolType === "netfs" || effectivePoolType === "iscsi" ? sourcePath.trim() || null : null,
      source_name: effectivePoolType === "logical" ? sourceName.trim() || null : null,
      source_devices: effectivePoolType === "logical" && sourceDevice.trim() ? [sourceDevice.trim()] : [],
      autostart: true,
      build_pool: true,
    };

    createPool.mutate(payload, {
      onSuccess: (created) => {
        toast({
          title: t("storageNetwork.poolDialog.createdTitle"),
          description: t("storageNetwork.poolDialog.createdDesc", {
            name: created.name,
            poolType: created.pool_type,
          }),
        });
        onOpenChange(false);
        setName("");
      },
      onError: (err) =>
        toast({
          variant: "destructive",
          title: t("storageNetwork.poolDialog.createErrorTitle"),
          description: err instanceof Error ? err.message : t("storageNetwork.poolDialog.createErrorFallback"),
        }),
    });
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{t("storageNetwork.poolDialog.title")}</DialogTitle>
          <DialogDescription>{t("storageNetwork.poolDialog.description")}</DialogDescription>
        </DialogHeader>
        <form onSubmit={handleSubmit} className="space-y-4">
          {clusters.length > 0 ? (
            <label className="flex cursor-pointer items-center gap-2 rounded-lg border bg-muted/30 px-3 py-2 text-xs">
              <Checkbox
                checked={sharedCluster}
                onCheckedChange={(checked) => {
                  const next = Boolean(checked);
                  setSharedCluster(next);
                  if (next) setPoolType("netfs");
                }}
              />
              <span className="font-medium">{t("storageNetwork.poolDialog.sharedClusterToggle")}</span>
            </label>
          ) : null}

          <div className="grid gap-3 sm:grid-cols-2">
            {sharedCluster ? (
              <Field label={t("storageNetwork.poolDialog.targetClusterLabel")} required>
                <ResourceSelect
                  value={effectiveClusterId}
                  onValueChange={setClusterId}
                  placeholder={t("storageNetwork.poolDialog.targetClusterPlaceholder")}
                  title={t("storageNetwork.poolDialog.targetClusterLabel")}
                  options={clusters.map((cluster) => ({ value: cluster.id, label: cluster.name }))}
                />
              </Field>
            ) : (
              <Field label={t("storageNetwork.poolDialog.hostNodeLabel")} required>
                <ResourceSelect
                  value={effectiveNodeId}
                  onValueChange={setNodeId}
                  placeholder={t("storageNetwork.poolDialog.hostNodePlaceholder")}
                  title={t("storageNetwork.poolDialog.hostNodeLabel")}
                  options={nodes.map((node) => ({
                    value: node.id,
                    label: node.name,
                    filters: { [t("common.status")]: node.status, [t("nav.sections.clusters")]: node.cluster_name },
                    keywords: [node.hostname ?? ""],
                  }))}
                />
              </Field>
            )}
            <Field label={t("storageNetwork.poolDialog.backendTypeLabel")} required>
              <Select
                value={effectivePoolType}
                disabled={sharedCluster}
                onValueChange={(val) => setPoolType(val as PoolKind)}
              >
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="dir">{t("storageNetwork.poolDialog.typeDir")}</SelectItem>
                  <SelectItem value="netfs">{t("storageNetwork.poolDialog.typeNetfs")}</SelectItem>
                  <SelectItem value="iscsi">{t("storageNetwork.poolDialog.typeIscsi")}</SelectItem>
                  <SelectItem value="logical">{t("storageNetwork.poolDialog.typeLogical")}</SelectItem>
                </SelectContent>
              </Select>
            </Field>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <Field label={t("storageNetwork.poolDialog.poolNameLabel")} htmlFor="pool-name" required>
              <Input
                id="pool-name"
                value={name}
                placeholder={t("storageNetwork.poolDialog.poolNamePlaceholder")}
                onChange={(e) => setName(e.target.value)}
              />
            </Field>
            <Field label={t("storageNetwork.poolDialog.targetPathLabel")} htmlFor="pool-target" required>
              <Input
                id="pool-target"
                value={targetPath}
                placeholder="/var/lib/libvirt/images/pool"
                onChange={(e) => setTargetPath(e.target.value)}
              />
            </Field>
          </div>

          {effectivePoolType === "netfs" || effectivePoolType === "iscsi" ? (
            <div className="grid gap-3 sm:grid-cols-3">
              <Field label={t("storageNetwork.poolDialog.sourceHostLabel")} htmlFor="pool-src-host" required>
                <Input
                  id="pool-src-host"
                  value={sourceHost}
                  placeholder="10.0.0.10"
                  onChange={(e) => setSourceHost(e.target.value)}
                />
              </Field>
              <Field
                label={
                  effectivePoolType === "netfs"
                    ? t("storageNetwork.poolDialog.nfsExportPathLabel")
                    : t("storageNetwork.poolDialog.targetIqnLabel")
                }
                htmlFor="pool-src-path"
                required
              >
                <Input
                  id="pool-src-path"
                  value={sourcePath}
                  placeholder={effectivePoolType === "netfs" ? "/exports/vms" : "iqn.2024-01.org.example:san"}
                  onChange={(e) => setSourcePath(e.target.value)}
                />
              </Field>
              {effectivePoolType === "iscsi" ? (
                <Field label={t("storageNetwork.poolDialog.portOptionalLabel")} htmlFor="pool-src-port">
                  <Input
                    id="pool-src-port"
                    type="number"
                    min={1}
                    max={65535}
                    placeholder="3260"
                    value={sourcePort}
                    onChange={(e) => setSourcePort(e.target.value)}
                  />
                </Field>
              ) : (
                <Field label={t("storageNetwork.poolDialog.nfsVersionLabel")}>
                  <Select value={nfsVersion} onValueChange={(v) => setNfsVersion(v as NfsVersionOpt)}>
                    <SelectTrigger>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="auto">{t("storageNetwork.poolDialog.nfsVersionAuto")}</SelectItem>
                      <SelectItem value="4.2">NFSv4.2</SelectItem>
                      <SelectItem value="4.1">NFSv4.1</SelectItem>
                      <SelectItem value="4">NFSv4</SelectItem>
                      <SelectItem value="3">NFSv3</SelectItem>
                    </SelectContent>
                  </Select>
                </Field>
              )}
            </div>
          ) : null}

          {effectivePoolType === "logical" ? (
            <div className="grid gap-3 sm:grid-cols-2">
              <Field label={t("storageNetwork.poolDialog.vgNameLabel")} htmlFor="pool-vg" required>
                <Input
                  id="pool-vg"
                  value={sourceName}
                  placeholder="vg_vms"
                  onChange={(e) => setSourceName(e.target.value)}
                />
              </Field>
              <Field label={t("storageNetwork.poolDialog.blockDeviceLabel")} htmlFor="pool-dev">
                <Input
                  id="pool-dev"
                  value={sourceDevice}
                  placeholder="/dev/sdb"
                  onChange={(e) => setSourceDevice(e.target.value)}
                />
              </Field>
            </div>
          ) : null}

          {effectivePoolType !== "dir" ? (
            <div className="space-y-2 rounded-lg border bg-muted/20 p-3">
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-medium text-muted-foreground">
                  {t("storageNetwork.poolDialog.discoveryHeading")}
                </span>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={!effectiveNodeId || discoverSources.isPending}
                  onClick={() =>
                    discoverSources.mutate(
                      {
                        node_id: effectiveNodeId,
                        pool_type: effectivePoolType,
                        source_host: sourceHost.trim() || null,
                        source_port: sourcePort.trim() ? Number(sourcePort) : null,
                      },
                      {
                        onSuccess: (items) => {
                          setDiscovered(items);
                          if (items.length === 0) {
                            toast({
                              title: t("storageNetwork.poolDialog.noSourcesTitle"),
                              description: t("storageNetwork.poolDialog.noSourcesDesc", {
                                poolType: effectivePoolType,
                              }),
                            });
                          }
                        },
                        onError: (err) =>
                          toast({
                            variant: "destructive",
                            title: t("storageNetwork.poolDialog.discoveryFailedTitle"),
                            description:
                              err instanceof Error ? err.message : t("storageNetwork.poolDialog.discoveryFailedFallback"),
                          }),
                      }
                    )
                  }
                >
                  {discoverSources.isPending
                    ? t("storageNetwork.poolDialog.probing")
                    : t("storageNetwork.poolDialog.discoverTargets")}
                </Button>
              </div>
              {discovered.length > 0 ? (
                <div className="flex flex-wrap gap-1.5">
                  {discovered.map((entry, idx) => (
                    <Button
                      key={`${entry.summary}-${idx}`}
                      type="button"
                      size="sm"
                      variant="secondary"
                      className="h-7 text-xs"
                      onClick={() => {
                        if (entry.source_host) setSourceHost(entry.source_host);
                        if (entry.source_path) setSourcePath(entry.source_path);
                        if (entry.source_name) setSourceName(entry.source_name);
                        const firstDev = entry.devices?.[0];
                        if (firstDev) setSourceDevice(firstDev);
                      }}
                    >
                      {entry.summary}
                    </Button>
                  ))}
                </div>
              ) : null}
            </div>
          ) : null}

          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              {t("common.cancel")}
            </Button>
            <Button
              type="submit"
              disabled={(sharedCluster ? !effectiveClusterId : !effectiveNodeId) || !name.trim() || createPool.isPending}
            >
              {createPool.isPending ? t("common.creating") : t("storageNetwork.poolDialog.createSubmit")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

export function DatastoreBrowserSheet({ pool, onClose }: { pool: PoolItem | null; onClose: () => void }) {
  const { t, formatBytes } = useI18n();
  const { toast } = useToast();
  const nodeId = pool?.node_id ?? "";
  const poolUuid = pool?.pool_uuid ?? "";
  const imageStatusQuery = useImageStorageStatus({ enabled: Boolean(pool) });
  const poolsQuery = usePools({ enabled: Boolean(pool) });
  const volumesQuery = usePoolVolumes(nodeId, poolUuid, { enabled: Boolean(pool) });
  const createVol = useCreatePoolVolume(nodeId, poolUuid);
  const uploadVol = useUploadPoolVolume(nodeId, poolUuid);
  const pullVolUrl = usePullPoolVolumeFromUrl(nodeId, poolUuid);
  const cloneVol = useClonePoolVolume(nodeId, poolUuid);
  const resizeVol = useResizePoolVolume(nodeId, poolUuid);
  const deleteVol = useDeletePoolVolume(nodeId, poolUuid);
  const refreshPool = useRefreshStoragePool();
  const deletePool = useDeleteStoragePool();

  const [volName, setVolName] = React.useState("");
  const [capacityGib, setCapacityGib] = React.useState("20");
  const [format, setFormat] = React.useState<"qcow2" | "raw">("qcow2");
  const [uploadFile, setUploadFile] = React.useState<File | null>(null);
  const [uploadVolName, setUploadVolName] = React.useState("");
  const [uploadFormat, setUploadFormat] = React.useState<"raw" | "qcow2">("raw");
  const [validateUploadImage, setValidateUploadImage] = React.useState(false);
  const [pullUrl, setPullUrl] = React.useState("");
  const [pullVolName, setPullVolName] = React.useState("");
  const [pullMediaKind, setPullMediaKind] = React.useState<"image" | "iso">("image");
  const [pullSha256, setPullSha256] = React.useState("");
  const [uploadProgress, setUploadProgress] = React.useState<UploadProgress | null>(null);
  const [cloneSource, setCloneSource] = React.useState<string | null>(null);
  const [cloneTargetName, setCloneTargetName] = React.useState("");
  const [cloneTargetPool, setCloneTargetPool] = React.useState("");
  const [resizeTarget, setResizeTarget] = React.useState<{ name: string; currentBytes: number } | null>(null);
  const [resizeGib, setResizeGib] = React.useState("20");

  const sameHostPools = React.useMemo(
    () => (poolsQuery.data ?? []).filter((p) => p.node_id === nodeId && p.state === "running"),
    [poolsQuery.data, nodeId]
  );
  const volumes = volumesQuery.data ?? [];
  const poolUnreachable = Boolean(pool && (pool.state !== "running" || pool.stale)) || volumesQuery.isError;
  const showContainerUnreachableWarning = Boolean(imageStatusQuery.data?.running_in_container) && poolUnreachable;

  return (
    <Sheet open={Boolean(pool)} onOpenChange={(open) => !open && onClose()}>
      <SheetContent side="right" className="w-full overflow-y-auto sm:max-w-xl">
        <SheetHeader>
          <div className="flex items-center justify-between gap-2">
            <div>
              <SheetTitle className="flex items-center gap-2">
                <FolderOpen className="size-4" aria-hidden="true" />
                {t("storageNetwork.datastoreBrowser.title", {
                  name: pool?.name ?? t("storageNetwork.datastoreBrowser.datastoreFallback"),
                })}
              </SheetTitle>
              <SheetDescription>
                {pool ? `${pool.node_name} · ${pool.type} · ${pool.target_path ?? pool.pool_uuid}` : ""}
              </SheetDescription>
            </div>
            {pool ? (
              <div className="flex items-center gap-1.5">
                <Button
                  size="sm"
                  variant="outline"
                  disabled={refreshPool.isPending}
                  onClick={() =>
                    refreshPool.mutate(
                      { nodeId: pool.node_id, poolUuid: pool.pool_uuid },
                      { onSuccess: () => toast({ title: t("storageNetwork.datastoreBrowser.poolRefreshed") }) }
                    )
                  }
                >
                  {t("common.refresh")}
                </Button>
                <Button
                  size="sm"
                  variant="destructive"
                  disabled={deletePool.isPending}
                  onClick={() =>
                    deletePool.mutate(
                      { nodeId: pool.node_id, poolUuid: pool.pool_uuid, allNodes: pool.shared },
                      {
                        onSuccess: () => {
                          toast({ title: t("storageNetwork.datastoreBrowser.poolRemoved") });
                          onClose();
                        },
                        onError: (err) =>
                          toast({
                            variant: "destructive",
                            title: t("storageNetwork.datastoreBrowser.removeFailedTitle"),
                            description:
                              err instanceof Error
                                ? err.message
                                : t("storageNetwork.datastoreBrowser.removeFailedFallback"),
                          }),
                      }
                    )
                  }
                >
                  {t("storageNetwork.datastoreBrowser.removePool")}
                </Button>
              </div>
            ) : null}
          </div>
        </SheetHeader>

        <div className="space-y-6 p-6">
          {showContainerUnreachableWarning ? (
            <Alert className="border-status-warning/40 bg-status-warning/10 text-status-warning [&>svg]:text-status-warning">
              <AlertTriangle className="size-4" aria-hidden="true" />
              <AlertTitle className="text-xs font-semibold">
                {t("storageNetwork.datastoreBrowser.containerUnreachableTitle")}
              </AlertTitle>
              <AlertDescription className="text-xs">
                {t("storageNetwork.datastoreBrowser.containerUnreachableDesc")}
              </AlertDescription>
            </Alert>
          ) : null}

          <form
            className="grid gap-3 rounded-xl border bg-card p-4 sm:grid-cols-4"
            onSubmit={(e) => {
              e.preventDefault();
              if (!volName.trim()) return;
              createVol.mutate(
                { name: volName.trim(), capacity_gib: Math.max(1, Number(capacityGib) || 1), format },
                {
                  onSuccess: () => {
                    toast({ title: t("storageNetwork.datastoreBrowser.volumeCreated"), description: volName.trim() });
                    setVolName("");
                  },
                  onError: (err) =>
                    toast({
                      variant: "destructive",
                      title: t("storageNetwork.datastoreBrowser.volumeErrorTitle"),
                      description:
                        err instanceof Error ? err.message : t("storageNetwork.datastoreBrowser.volumeErrorFallback"),
                    }),
                }
              );
            }}
          >
            <div className="sm:col-span-2">
              <Field label={t("storageNetwork.datastoreBrowser.volumeNameLabel")} htmlFor="vol-name" required>
                <Input
                  id="vol-name"
                  value={volName}
                  placeholder="scratch-01.qcow2"
                  onChange={(e) => setVolName(e.target.value)}
                />
              </Field>
            </div>
            <Field label={t("storageNetwork.datastoreBrowser.sizeGibLabel")} htmlFor="vol-size">
              <Input
                id="vol-size"
                type="number"
                min={1}
                value={capacityGib}
                onChange={(e) => setCapacityGib(e.target.value)}
              />
            </Field>
            <Field label={t("storageNetwork.datastoreBrowser.formatLabel")}>
              <Select value={format} onValueChange={(v) => setFormat(v as "qcow2" | "raw")}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="qcow2">qcow2</SelectItem>
                  <SelectItem value="raw">raw</SelectItem>
                </SelectContent>
              </Select>
            </Field>
            <div className="sm:col-span-4">
              <Button type="submit" size="sm" disabled={!volName.trim() || createVol.isPending} className="gap-1.5">
                <Plus className="size-3.5" aria-hidden="true" />
                {t("storageNetwork.datastoreBrowser.allocateVolume")}
              </Button>
            </div>
          </form>

          <form
            className="grid gap-3 rounded-xl border bg-card p-4 sm:grid-cols-4"
            onSubmit={(e) => {
              e.preventDefault();
              if (!uploadFile || !uploadVolName.trim()) return;
              uploadVol.mutate(
                {
                  file: uploadFile,
                  volumeName: uploadVolName.trim(),
                  format: uploadFormat,
                  validateImage: validateUploadImage,
                  onProgress: setUploadProgress,
                },
                {
                  onSuccess: () => {
                    toast({
                      title: t("storageNetwork.datastoreBrowser.uploadSuccessTitle"),
                      description: uploadVolName.trim(),
                    });
                    setUploadFile(null);
                    setUploadVolName("");
                    setUploadProgress(null);
                  },
                  onError: (err) => {
                    setUploadProgress(null);
                    toast({
                      variant: "destructive",
                      title: t("storageNetwork.datastoreBrowser.uploadErrorTitle"),
                      description:
                        err instanceof Error ? err.message : t("storageNetwork.datastoreBrowser.uploadErrorFallback"),
                    });
                  },
                }
              );
            }}
          >
            <div className="sm:col-span-2">
              <Field label={t("storageNetwork.datastoreBrowser.uploadFileLabel")} htmlFor="vol-upload-file" required>
                <Input
                  id="vol-upload-file"
                  type="file"
                  onChange={(e) => {
                    const picked = e.target.files?.[0] ?? null;
                    setUploadFile(picked);
                    if (picked) {
                      setUploadVolName(picked.name);
                      const isQcow = picked.name.toLowerCase().endsWith(".qcow2");
                      setUploadFormat(isQcow ? "qcow2" : "raw");
                      setValidateUploadImage(isQcow);
                    }
                  }}
                />
              </Field>
            </div>
            <Field label={t("storageNetwork.datastoreBrowser.volumeNameLabel")} htmlFor="vol-upload-name" required>
              <Input
                id="vol-upload-name"
                value={uploadVolName}
                placeholder="image.qcow2"
                onChange={(e) => setUploadVolName(e.target.value)}
              />
            </Field>
            <Field label={t("storageNetwork.datastoreBrowser.formatLabel")}>
              <Select value={uploadFormat} onValueChange={(v) => setUploadFormat(v as "raw" | "qcow2")}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="raw">raw</SelectItem>
                  <SelectItem value="qcow2">qcow2</SelectItem>
                </SelectContent>
              </Select>
            </Field>
            <div className="flex flex-wrap items-center justify-between gap-3 sm:col-span-4">
              <label className="flex cursor-pointer items-center gap-2 text-xs text-muted-foreground">
                <Checkbox
                  checked={validateUploadImage}
                  onCheckedChange={(checked) => setValidateUploadImage(Boolean(checked))}
                />
                {t("storageNetwork.datastoreBrowser.validateQemuImgLabel")}
              </label>
              <Button
                type="submit"
                size="sm"
                variant="secondary"
                disabled={!uploadFile || !uploadVolName.trim() || uploadVol.isPending}
                className="gap-1.5"
              >
                <CloudUpload className="size-3.5" aria-hidden="true" />
                {t("storageNetwork.datastoreBrowser.uploadVolumeBtn")}
              </Button>
            </div>
            {uploadProgress ? (
              <div className="space-y-1 sm:col-span-4">
                <p className="text-xs text-muted-foreground">{uploadProgress.label}</p>
                <Progress value={(uploadProgress.fraction ?? 0.5) * 100} className="h-1.5" />
              </div>
            ) : null}
          </form>

          <form
            className="grid gap-3 rounded-xl border bg-card p-4 sm:grid-cols-4"
            onSubmit={(e) => {
              e.preventDefault();
              if (!pullUrl.trim() || !pullVolName.trim()) return;
              pullVolUrl.mutate(
                {
                  sourceUrl: pullUrl.trim(),
                  volumeName: pullVolName.trim(),
                  mediaKind: pullMediaKind,
                  expectedSha256: pullSha256.trim() || undefined,
                },
                {
                  onSuccess: () => {
                    toast({
                      title: t("storageNetwork.datastoreBrowser.pullSuccessTitle"),
                      description: pullVolName.trim(),
                    });
                    setPullUrl("");
                    setPullVolName("");
                    setPullSha256("");
                  },
                  onError: (err) =>
                    toast({
                      variant: "destructive",
                      title: t("storageNetwork.datastoreBrowser.pullErrorTitle"),
                      description:
                        err instanceof Error ? err.message : t("storageNetwork.datastoreBrowser.uploadErrorFallback"),
                    }),
                }
              );
            }}
          >
            <p className="text-xs font-semibold text-foreground sm:col-span-4">
              {t("storageNetwork.datastoreBrowser.pullUrlHeading")}
            </p>
            <div className="sm:col-span-2">
              <Field label={t("computeCatalog.images.sourceUrlLabel")} htmlFor="vol-pull-url" required>
                <Input
                  id="vol-pull-url"
                  value={pullUrl}
                  placeholder={t("storageNetwork.datastoreBrowser.sourceUrlPlaceholder")}
                  onChange={(e) => setPullUrl(e.target.value)}
                />
              </Field>
            </div>
            <Field label={t("storageNetwork.datastoreBrowser.volumeNameLabel")} htmlFor="vol-pull-name" required>
              <Input
                id="vol-pull-name"
                value={pullVolName}
                placeholder="ubuntu-24.04.qcow2"
                onChange={(e) => setPullVolName(e.target.value)}
              />
            </Field>
            <Field label={t("storageNetwork.datastoreBrowser.formatLabel")}>
              <Select value={pullMediaKind} onValueChange={(v) => setPullMediaKind(v as "image" | "iso")}>
                <SelectTrigger>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="image">{t("storageNetwork.datastoreBrowser.mediaKindImage")}</SelectItem>
                  <SelectItem value="iso">{t("storageNetwork.datastoreBrowser.mediaKindIso")}</SelectItem>
                </SelectContent>
              </Select>
            </Field>
            <div className="sm:col-span-3">
              <Input
                value={pullSha256}
                placeholder={t("computeCatalog.images.expectedSha256Label")}
                onChange={(e) => setPullSha256(e.target.value)}
              />
            </div>
            <div className="flex items-center justify-end">
              <Button
                type="submit"
                size="sm"
                variant="secondary"
                disabled={!pullUrl.trim() || !pullVolName.trim() || pullVolUrl.isPending}
                className="w-full gap-1.5"
              >
                {pullVolUrl.isPending ? <Loader2 className="size-3.5 animate-spin" aria-hidden="true" /> : null}
                {t("storageNetwork.datastoreBrowser.pullUrlBtn")}
              </Button>
            </div>
          </form>

          {volumesQuery.isError && <QueryErrorState query={volumesQuery} />}

          {volumesQuery.isError && volumesQuery.data === undefined ? null : volumesQuery.isLoading ? (
            <div className="flex items-center justify-center gap-2 py-8 text-sm text-muted-foreground">
              <Loader2 className="size-4 animate-spin" aria-hidden="true" />
              {t("storageNetwork.datastoreBrowser.loading")}
            </div>
          ) : volumes.length === 0 ? (
            <EmptyState
              icon={HardDrive}
              title={t("storageNetwork.datastoreBrowser.emptyTitle")}
              description={t("storageNetwork.datastoreBrowser.emptyDescription")}
            />
          ) : (
            <div className="divide-y rounded-lg border">
              {volumes.map((vol) => (
                <div key={vol.name} className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 text-sm">
                  <div className="min-w-0 flex-1">
                    <p className="truncate font-mono text-xs font-medium">{vol.name}</p>
                    <p className="text-xs text-muted-foreground">
                      {t("storageNetwork.datastoreBrowser.volumeMeta", {
                        format: vol.format ?? vol.volume_type ?? t("storageNetwork.datastoreBrowser.volumeTypeFile"),
                        allocated: formatBytes(vol.allocation_bytes),
                        capacity: formatBytes(vol.capacity_bytes),
                      })}
                    </p>
                  </div>
                  <div className="flex items-center gap-1">
                    <Button asChild size="sm" variant="ghost" title={t("storageNetwork.datastoreBrowser.downloadAction")}>
                      <a href={poolVolumeDownloadUrl(nodeId, poolUuid, vol.name)} download={vol.name}>
                        <Download className="size-3.5" aria-hidden="true" />
                      </a>
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      title={t("storageNetwork.datastoreBrowser.cloneAction")}
                      onClick={() => {
                        setCloneSource(vol.name);
                        setCloneTargetName(`copy-${vol.name}`);
                        setCloneTargetPool(poolUuid);
                      }}
                    >
                      <Copy className="size-3.5" aria-hidden="true" />
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      title={t("storageNetwork.datastoreBrowser.resizeAction")}
                      onClick={() => {
                        const curGib = Math.max(1, Math.ceil(vol.capacity_bytes / (1 << 30)));
                        setResizeTarget({ name: vol.name, currentBytes: vol.capacity_bytes });
                        setResizeGib(String(curGib + 10));
                      }}
                    >
                      <Scaling className="size-3.5" aria-hidden="true" />
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      title={t("storageNetwork.datastoreBrowser.wipeDeleteAction")}
                      className="text-status-warning hover:text-status-warning/80"
                      disabled={deleteVol.isPending}
                      onClick={() =>
                        deleteVol.mutate(
                          { volumeName: vol.name, wipe: true },
                          {
                            onSuccess: () =>
                              toast({ title: t("storageNetwork.datastoreBrowser.volumeWiped"), description: vol.name }),
                            onError: (err) =>
                              toast({
                                variant: "destructive",
                                title: t("storageNetwork.datastoreBrowser.volumeErrorTitle"),
                                description:
                                  err instanceof Error
                                    ? err.message
                                    : t("storageNetwork.datastoreBrowser.volumeErrorFallback"),
                              }),
                          }
                        )
                      }
                    >
                      <Eraser className="size-3.5" aria-hidden="true" />
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      title={t("storageNetwork.datastoreBrowser.deleteAction")}
                      className="text-destructive hover:text-destructive"
                      disabled={deleteVol.isPending}
                      onClick={() =>
                        deleteVol.mutate(
                          { volumeName: vol.name, wipe: false },
                          {
                            onSuccess: () =>
                              toast({ title: t("storageNetwork.datastoreBrowser.volumeDeleted"), description: vol.name }),
                            onError: (err) =>
                              toast({
                                variant: "destructive",
                                title: t("storageNetwork.datastoreBrowser.volumeErrorTitle"),
                                description:
                                  err instanceof Error
                                    ? err.message
                                    : t("storageNetwork.datastoreBrowser.volumeErrorFallback"),
                              }),
                          }
                        )
                      }
                    >
                      <Trash2 className="size-3.5" aria-hidden="true" />
                    </Button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        <Dialog open={Boolean(cloneSource)} onOpenChange={(open) => !open && setCloneSource(null)}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>{t("storageNetwork.datastoreBrowser.cloneDialogTitle")}</DialogTitle>
              <DialogDescription>{cloneSource ?? ""}</DialogDescription>
            </DialogHeader>
            <form
              className="space-y-4"
              onSubmit={(e) => {
                e.preventDefault();
                if (!cloneSource || !cloneTargetName.trim()) return;
                cloneVol.mutate(
                  {
                    targetPoolUuid: cloneTargetPool || poolUuid,
                    body: {
                      source_volume_name: cloneSource,
                      target_volume_name: cloneTargetName.trim(),
                      source_pool_uuid: poolUuid,
                    },
                  },
                  {
                    onSuccess: (created) => {
                      toast({ title: t("storageNetwork.datastoreBrowser.cloneSuccess"), description: created.name });
                      setCloneSource(null);
                    },
                    onError: (err) =>
                      toast({
                        variant: "destructive",
                        title: t("storageNetwork.datastoreBrowser.volumeErrorTitle"),
                        description:
                          err instanceof Error ? err.message : t("storageNetwork.datastoreBrowser.volumeErrorFallback"),
                      }),
                  }
                );
              }}
            >
              <Field label={t("storageNetwork.datastoreBrowser.cloneTargetNameLabel")} htmlFor="clone-target-name" required>
                <Input
                  id="clone-target-name"
                  value={cloneTargetName}
                  onChange={(e) => setCloneTargetName(e.target.value)}
                />
              </Field>
              {sameHostPools.length > 0 ? (
                <Field label={t("storageNetwork.datastoreBrowser.cloneTargetPoolLabel")}>
                  <ResourceSelect
                    value={cloneTargetPool || poolUuid}
                    onValueChange={setCloneTargetPool}
                    title={t("storageNetwork.datastoreBrowser.cloneTargetPoolLabel")}
                    options={sameHostPools.map((p) => ({ value: p.pool_uuid, label: `${p.name} (${formatBytes(p.available_bytes)})` }))}
                  />
                </Field>
              ) : null}
              <DialogFooter className="pt-2">
                <Button type="button" variant="outline" onClick={() => setCloneSource(null)}>
                  {t("common.cancel")}
                </Button>
                <Button type="submit" disabled={!cloneTargetName.trim() || cloneVol.isPending}>
                  {t("storageNetwork.datastoreBrowser.cloneAction")}
                </Button>
              </DialogFooter>
            </form>
          </DialogContent>
        </Dialog>

        <Dialog open={Boolean(resizeTarget)} onOpenChange={(open) => !open && setResizeTarget(null)}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>{t("storageNetwork.datastoreBrowser.resizeDialogTitle")}</DialogTitle>
              <DialogDescription>{resizeTarget?.name ?? ""}</DialogDescription>
            </DialogHeader>
            <form
              className="space-y-4"
              onSubmit={(e) => {
                e.preventDefault();
                if (!resizeTarget) return;
                resizeVol.mutate(
                  {
                    volumeName: resizeTarget.name,
                    body: { capacity_gib: Math.max(1, Number(resizeGib) || 1) },
                  },
                  {
                    onSuccess: () => {
                      toast({
                        title: t("storageNetwork.datastoreBrowser.resizeSuccess"),
                        description: `${resizeTarget.name} -> ${resizeGib} GiB`,
                      });
                      setResizeTarget(null);
                    },
                    onError: (err) =>
                      toast({
                        variant: "destructive",
                        title: t("storageNetwork.datastoreBrowser.volumeErrorTitle"),
                        description:
                          err instanceof Error ? err.message : t("storageNetwork.datastoreBrowser.volumeErrorFallback"),
                      }),
                  }
                );
              }}
            >
              <Field
                label={t("storageNetwork.datastoreBrowser.sizeGibLabel")}
                htmlFor="resize-gib"
                hint={
                  resizeTarget
                    ? t("storageNetwork.datastoreBrowser.resizeCurrentHint", {
                        current: formatBytes(resizeTarget.currentBytes),
                      })
                    : undefined
                }
                required
              >
                <Input
                  id="resize-gib"
                  type="number"
                  min={resizeTarget ? Math.max(1, Math.ceil(resizeTarget.currentBytes / (1 << 30))) : 1}
                  value={resizeGib}
                  onChange={(e) => setResizeGib(e.target.value)}
                />
              </Field>
              <DialogFooter className="pt-2">
                <Button type="button" variant="outline" onClick={() => setResizeTarget(null)}>
                  {t("common.cancel")}
                </Button>
                <Button type="submit" disabled={resizeVol.isPending}>
                  {t("storageNetwork.datastoreBrowser.resizeAction")}
                </Button>
              </DialogFooter>
            </form>
          </DialogContent>
        </Dialog>
      </SheetContent>
    </Sheet>
  );
}

export function StoragePoliciesSection({ admin }: { admin: boolean }) {
  const { t } = useI18n();
  const { toast } = useToast();
  const policiesQuery = useStoragePolicies();
  const createPolicy = useCreateStoragePolicy();
  const deletePolicy = useDeleteStoragePolicy();

  const [createOpen, setCreateOpen] = React.useState(false);
  const [name, setName] = React.useState("");
  const [poolType, setPoolType] = React.useState<PoolKind>("dir");
  const [cache, setCache] = React.useState<"default" | "none" | "writeback">("none");
  const [discard, setDiscard] = React.useState<"default" | "unmap" | "ignore">("unmap");

  const policies = policiesQuery.data ?? [];

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.storage")}
        title={t("nav.sections.storage-policies")}
        description={t("sections.descriptions.storage-policies")}
        actions={
          admin ? (
            <Button onClick={() => setCreateOpen(true)} className="gap-1.5">
              <Plus className="size-4" aria-hidden="true" />
              {t("storageNetwork.policies.newPolicy")}
            </Button>
          ) : null
        }
      />

      <Card>
        <CardHeader className="border-b pb-4">
          <div className="flex items-center gap-2">
            <ShieldCheck className="size-4 text-muted-foreground" aria-hidden="true" />
            <div>
              <CardTitle>{t("storageNetwork.policies.cardTitle")}</CardTitle>
              <CardDescription>{t("storageNetwork.policies.cardDescription")}</CardDescription>
            </div>
          </div>
        </CardHeader>
        <CardContent className="p-0">
          {policies.length === 0 ? (
            <EmptyState
              icon={ShieldCheck}
              title={t("storageNetwork.policies.emptyTitle")}
              description={t("storageNetwork.policies.emptyDescription")}
            />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">{t("storageNetwork.policies.colPolicy")}</TableHead>
                  <TableHead>{t("storageNetwork.policies.colPoolTypes")}</TableHead>
                  <TableHead>{t("storageNetwork.policies.colCacheDiscard")}</TableHead>
                  <TableHead className="pr-6 text-right">{t("storageNetwork.policies.colAction")}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {policies.map((pol) => (
                  <TableRow key={pol.id}>
                    <TableCell className="pl-6 font-medium">{pol.name}</TableCell>
                    <TableCell>
                      <div className="flex flex-wrap gap-1">
                        {pol.pool_types.map((poolKind) => (
                          <Badge key={poolKind} variant="outline" className="font-mono text-[11px]">
                            {poolKind}
                          </Badge>
                        ))}
                      </div>
                    </TableCell>
                    <TableCell className="text-xs text-muted-foreground">
                      {t("storageNetwork.policies.cacheDiscardSummary", {
                        cache: pol.disk_cache ?? t("storageNetwork.policies.defaultVal"),
                        discard: pol.disk_discard ?? t("storageNetwork.policies.defaultVal"),
                      })}
                      {pol.read_iops_sec || pol.write_iops_sec
                        ? t("storageNetwork.policies.iopsSummary", {
                            read: pol.read_iops_sec ?? "∞",
                            write: pol.write_iops_sec ?? "∞",
                          })
                        : ""}
                    </TableCell>
                    <TableCell className="pr-6 text-right">
                      {admin ? (
                        <Button size="sm" variant="ghost" onClick={() => deletePolicy.mutate(pol.id)}>
                          <Trash2 className="size-3.5 text-destructive" aria-hidden="true" />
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

      <PolicyComplianceCard />

      {admin ? (
        <Dialog open={createOpen} onOpenChange={setCreateOpen}>
          <DialogContent>
            <DialogHeader>
              <DialogTitle>{t("storageNetwork.policies.dialogTitle")}</DialogTitle>
              <DialogDescription>{t("storageNetwork.policies.dialogDescription")}</DialogDescription>
            </DialogHeader>
            <form
              className="space-y-4"
              onSubmit={(e) => {
                e.preventDefault();
                if (!name.trim()) return;
                createPolicy.mutate(
                  {
                    name: name.trim(),
                    description: "",
                    pool_types: [poolType],
                    disk_cache: cache === "default" ? null : cache,
                    disk_discard: discard === "default" ? null : discard,
                  },
                  {
                    onSuccess: () => {
                      toast({ title: t("storageNetwork.policies.createdTitle"), description: name.trim() });
                      setName("");
                      setCreateOpen(false);
                    },
                    onError: (err) =>
                      toast({
                        variant: "destructive",
                        title: t("storageNetwork.policies.createErrorTitle"),
                        description:
                          err instanceof Error ? err.message : t("storageNetwork.policies.createErrorFallback"),
                      }),
                  }
                );
              }}
            >
              <Field label={t("storageNetwork.policies.policyNameLabel")} htmlFor="pol-name" required>
                <Input
                  id="pol-name"
                  value={name}
                  placeholder="fast-nvme"
                  onChange={(e) => setName(e.target.value)}
                />
              </Field>
              <div className="grid gap-3 sm:grid-cols-3">
                <Field label={t("storageNetwork.policies.allowedPoolTypeLabel")}>
                  <Select value={poolType} onValueChange={(v) => setPoolType(v as PoolKind)}>
                    <SelectTrigger>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="dir">dir</SelectItem>
                      <SelectItem value="netfs">netfs</SelectItem>
                      <SelectItem value="iscsi">iscsi</SelectItem>
                      <SelectItem value="logical">logical</SelectItem>
                    </SelectContent>
                  </Select>
                </Field>
                <Field label={t("storageNetwork.policies.diskCacheLabel")}>
                  <Select value={cache} onValueChange={(v) => setCache(v as "default" | "none" | "writeback")}>
                    <SelectTrigger>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="default">{t("storageNetwork.policies.optionDefault")}</SelectItem>
                      <SelectItem value="none">none</SelectItem>
                      <SelectItem value="writeback">writeback</SelectItem>
                    </SelectContent>
                  </Select>
                </Field>
                <Field label={t("storageNetwork.policies.discardLabel")}>
                  <Select value={discard} onValueChange={(v) => setDiscard(v as "default" | "unmap" | "ignore")}>
                    <SelectTrigger>
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="default">{t("storageNetwork.policies.optionDefault")}</SelectItem>
                      <SelectItem value="unmap">unmap</SelectItem>
                      <SelectItem value="ignore">ignore</SelectItem>
                    </SelectContent>
                  </Select>
                </Field>
              </div>
              <DialogFooter className="pt-2">
                <Button type="button" variant="outline" onClick={() => setCreateOpen(false)}>
                  {t("common.cancel")}
                </Button>
                <Button type="submit" disabled={!name.trim() || createPolicy.isPending}>
                  {t("storageNetwork.policies.createSubmit")}
                </Button>
              </DialogFooter>
            </form>
          </DialogContent>
        </Dialog>
      ) : null}
    </div>
  );
}

export function IsosOvaSection({
  projectId,
  admin,
  onNavigate,
}: {
  projectId: string;
  admin: boolean;
  onNavigate?: (section: SectionId) => void;
}) {
  const { t, locale, formatAge, formatBytes } = useI18n();
  const { toast } = useToast();
  const isosQuery = useIsos(projectId);
  const poolsQuery = usePools({ enabled: admin });
  const imageStatusQuery = useImageStorageStatus({ enabled: admin });
  const uploadIso = useUploadIso(projectId);
  const pullIsoUrl = usePullIsoFromUrl(projectId);
  const deleteIso = useDeleteIso(projectId);
  const importOva = useImportOva(projectId);

  const [uploadIsoOpen, setUploadIsoOpen] = React.useState(false);
  const [importOvaOpen, setImportOvaOpen] = React.useState(false);
  const [isoUploadMode, setIsoUploadMode] = React.useState<"file" | "url">("file");
  const [isoName, setIsoName] = React.useState("");
  const [isoFile, setIsoFile] = React.useState<File | null>(null);
  const [isoSourceUrl, setIsoSourceUrl] = React.useState("");
  const [isoExpectedSha, setIsoExpectedSha] = React.useState("");
  const [selectedPoolKey, setSelectedPoolKey] = React.useState<string>("");
  const [ovaPoolKey, setOvaPoolKey] = React.useState<string>("");
  const [isoProgress, setIsoProgress] = React.useState<UploadProgress | null>(null);
  const [ovaFile, setOvaFile] = React.useState<File | null>(null);
  const [ovaProgress, setOvaProgress] = React.useState<UploadProgress | null>(null);

  const activePools = React.useMemo(
    () => (poolsQuery.data ?? []).filter((p) => p.state === "running" && !p.stale),
    [poolsQuery.data]
  );
  const backendStoreConfigured = Boolean(imageStatusQuery.data?.configured);
  const effectivePoolKey =
    selectedPoolKey ||
    (activePools[0] ? `${activePools[0].node_id}:${activePools[0].pool_uuid}` : backendStoreConfigured ? "__backend__" : "");
  const effectiveOvaPoolKey =
    ovaPoolKey ||
    (activePools[0] ? `${activePools[0].node_id}:${activePools[0].pool_uuid}` : backendStoreConfigured ? "__backend__" : "");
  const isos = isosQuery.data ?? [];

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.storage")}
        title={t("nav.sections.isos")}
        description={t("sections.descriptions.isos")}
        actions={
          admin ? (
            <div className="flex flex-wrap items-center gap-2">
              <Button variant="outline" onClick={() => setImportOvaOpen(true)} className="gap-1.5">
                <PackagePlus className="size-4" aria-hidden="true" />
                {t("storageNetwork.isos.importOva")}
              </Button>
              <Button onClick={() => setUploadIsoOpen(true)} className="gap-1.5">
                <Plus className="size-4" aria-hidden="true" />
                {t("storageNetwork.isos.uploadIso")}
              </Button>
            </div>
          ) : null
        }
      />

      <ImageStorageNotice admin={admin} onNavigate={onNavigate} />

      <Card>
        <CardHeader className="border-b pb-4">
          <div className="flex items-center gap-2">
            <Disc3 className="size-4 text-muted-foreground" aria-hidden="true" />
            <div>
              <CardTitle>{t("storageNetwork.isos.cardTitle")}</CardTitle>
              <CardDescription>{t("storageNetwork.isos.cardDescription")}</CardDescription>
            </div>
          </div>
        </CardHeader>
        <CardContent className="p-0">
          {isos.length === 0 ? (
            <EmptyState
              icon={Disc3}
              title={t("storageNetwork.isos.emptyTitle")}
              description={t("storageNetwork.isos.emptyDescription")}
            />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">{t("storageNetwork.isos.colIsoName")}</TableHead>
                  <TableHead>{t("storageNetwork.isos.colSize")}</TableHead>
                  <TableHead>{t("storageNetwork.isos.colState")}</TableHead>
                  <TableHead>{t("storageNetwork.isos.colUploaded")}</TableHead>
                  <TableHead className="pr-6 text-right">{t("storageNetwork.isos.colAction")}</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {isos.map((iso) => (
                  <TableRow key={iso.id}>
                    <TableCell className="pl-6">
                      <div className="space-y-0.5">
                        <span className="font-medium">{iso.name}</span>
                        {iso.volume_name ? (
                          <p className="font-mono text-[11px] text-muted-foreground">{iso.volume_name}</p>
                        ) : null}
                      </div>
                    </TableCell>
                    <TableCell className="tabular-nums text-muted-foreground">{formatBytes(iso.size_bytes)}</TableCell>
                    <TableCell>
                      <StatusBadge status={iso.state} />
                    </TableCell>
                    <TableCell className="text-xs text-muted-foreground">{formatAge(iso.created_at_unix_ms)}</TableCell>
                    <TableCell className="pr-6 text-right">
                      {admin ? (
                        <Button size="sm" variant="ghost" onClick={() => deleteIso.mutate(iso.id)}>
                          <Trash2 className="size-3.5 text-destructive" aria-hidden="true" />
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

      <PolicyComplianceCard />

      {admin ? (
        <>
          <Dialog open={uploadIsoOpen} onOpenChange={setUploadIsoOpen}>
            <DialogContent>
              <DialogHeader>
                <DialogTitle>{t("storageNetwork.isos.uploadDialogTitle")}</DialogTitle>
                <DialogDescription>{t("storageNetwork.isos.uploadDialogDesc")}</DialogDescription>
              </DialogHeader>
              <form
                className="space-y-4"
                onSubmit={(e) => {
                  e.preventDefault();
                  if (isoUploadMode === "url") {
                    if (!isoSourceUrl.trim() || !effectivePoolKey || effectivePoolKey === "__backend__") return;
                    const [targetNodeId, targetPoolUuid] = effectivePoolKey.split(":");
                    const finalName =
                      isoName.trim() || isoSourceUrl.trim().split("/").pop() || "downloaded.iso";
                    pullIsoUrl.mutate(
                      {
                        name: finalName,
                        sourceUrl: isoSourceUrl.trim(),
                        nodeId: targetNodeId,
                        poolUuid: targetPoolUuid,
                        expectedSha256: isoExpectedSha.trim() || undefined,
                      },
                      {
                        onSuccess: () => {
                          toast({ title: t("storageNetwork.isos.pullSuccess"), description: finalName });
                          setIsoName("");
                          setIsoSourceUrl("");
                          setIsoExpectedSha("");
                          setUploadIsoOpen(false);
                        },
                        onError: (err) => {
                          toast({
                            variant: "destructive",
                            title: t("storageNetwork.isos.uploadErrorTitle"),
                            description:
                              err instanceof Error ? err.message : t("storageNetwork.isos.uploadErrorFallback"),
                          });
                        },
                      }
                    );
                    return;
                  }
                  if (!isoFile || !effectivePoolKey) return;
                  const useBackend = effectivePoolKey === "__backend__";
                  const [targetNodeId, targetPoolUuid] = useBackend ? [null, null] : effectivePoolKey.split(":");
                  uploadIso.mutate(
                    {
                      file: isoFile,
                      name: isoName.trim() || isoFile.name,
                      nodeId: targetNodeId,
                      poolUuid: targetPoolUuid,
                      onProgress: setIsoProgress,
                    },
                    {
                      onSuccess: () => {
                        toast({
                          title: t("storageNetwork.isos.uploadSuccess"),
                          description: isoName.trim() || isoFile.name,
                        });
                        setIsoName("");
                        setIsoFile(null);
                        setIsoProgress(null);
                        setUploadIsoOpen(false);
                      },
                      onError: (err) => {
                        toast({
                          variant: "destructive",
                          title: t("storageNetwork.isos.uploadErrorTitle"),
                          description:
                            err instanceof Error ? err.message : t("storageNetwork.isos.uploadErrorFallback"),
                          action: imageStorageToastAction(err, {
                            admin,
                            onNavigate,
                            onBeforeNavigate: () => setUploadIsoOpen(false),
                            locale,
                          }),
                        });
                        setIsoProgress(null);
                      },
                    }
                  );
                }}
              >
                <ImageStorageNotice
                  admin={admin}
                  onNavigate={onNavigate}
                  onBeforeNavigate={() => setUploadIsoOpen(false)}
                />
                <div className="grid grid-cols-2 gap-2 rounded-lg bg-muted p-1">
                  <Button
                    type="button"
                    size="sm"
                    variant={isoUploadMode === "file" ? "default" : "ghost"}
                    onClick={() => setIsoUploadMode("file")}
                  >
                    {t("storageNetwork.isos.modeUploadFile")}
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant={isoUploadMode === "url" ? "default" : "ghost"}
                    onClick={() => setIsoUploadMode("url")}
                  >
                    {t("storageNetwork.isos.modePullUrl")}
                  </Button>
                </div>
                <Field label={t("storageNetwork.isos.targetPoolLabel")}>
                  <ResourceSelect
                    value={effectivePoolKey}
                    onValueChange={setSelectedPoolKey}
                    placeholder={t("storageNetwork.isos.targetPoolPlaceholder")}
                    title={t("storageNetwork.isos.targetPoolLabel")}
                    options={[
                      ...activePools.map((pool) => {
                        const key = `${pool.node_id}:${pool.pool_uuid}`;
                        return ({
                          value: key,
                          label: `${pool.node_name} · ${pool.name}${pool.shared ? ` · ${t("storageNetwork.pools.sharedBadge")}` : ""} (${formatBytes(pool.available_bytes)})`,
                          filters: { [t("workloads.colNode")]: pool.node_name },
                        });
                      }),
                      isoUploadMode === "file" && backendStoreConfigured ? { value: "__backend__", label: t("storageNetwork.isos.backendFallbackOption") } : null,
                    ]}
                  />
                </Field>
                <Field label={t("storageNetwork.isos.isoNameLabel")} htmlFor="iso-name">
                  <Input
                    id="iso-name"
                    value={isoName}
                    placeholder="debian-12-netinst.iso"
                    onChange={(e) => setIsoName(e.target.value)}
                  />
                </Field>
                {isoUploadMode === "url" ? (
                  <>
                    <Field label={t("storageNetwork.isos.sourceUrlLabel")} htmlFor="iso-source-url" required>
                      <Input
                        id="iso-source-url"
                        value={isoSourceUrl}
                        placeholder={t("storageNetwork.isos.sourceUrlPlaceholder")}
                        onChange={(e) => setIsoSourceUrl(e.target.value)}
                      />
                    </Field>
                    <Field label={t("storageNetwork.isos.expectedSha256Label")} htmlFor="iso-source-sha">
                      <Input
                        id="iso-source-sha"
                        value={isoExpectedSha}
                        placeholder="64 hex chars"
                        onChange={(e) => setIsoExpectedSha(e.target.value)}
                      />
                    </Field>
                  </>
                ) : (
                  <Input
                    type="file"
                    accept=".iso"
                    onChange={(e) => setIsoFile(e.target.files?.[0] ?? null)}
                  />
                )}
                {isoProgress ? (
                  <div className="space-y-1">
                    <p className="text-xs text-muted-foreground">{isoProgress.label}</p>
                    <Progress value={(isoProgress.fraction ?? 0.5) * 100} className="h-1.5" />
                  </div>
                ) : null}
                <DialogFooter className="pt-2">
                  <Button type="button" variant="outline" onClick={() => setUploadIsoOpen(false)}>
                    {t("common.cancel")}
                  </Button>
                  <Button
                    type="submit"
                    disabled={
                      isoUploadMode === "url"
                        ? !isoSourceUrl.trim() ||
                          !effectivePoolKey ||
                          effectivePoolKey === "__backend__" ||
                          pullIsoUrl.isPending
                        : !isoFile || !effectivePoolKey || uploadIso.isPending
                    }
                  >
                    {isoUploadMode === "url" ? t("storageNetwork.isos.pullSubmit") : t("storageNetwork.isos.uploadIso")}
                  </Button>
                </DialogFooter>
              </form>
            </DialogContent>
          </Dialog>

          <Dialog open={importOvaOpen} onOpenChange={setImportOvaOpen}>
            <DialogContent>
              <DialogHeader>
                <DialogTitle>{t("storageNetwork.isos.ovaDialogTitle")}</DialogTitle>
                <DialogDescription>{t("storageNetwork.isos.ovaDialogDesc")}</DialogDescription>
              </DialogHeader>
              <form
                className="space-y-4"
                onSubmit={(e) => {
                  e.preventDefault();
                  if (!ovaFile || !effectiveOvaPoolKey) return;
                  const useBackend = effectiveOvaPoolKey === "__backend__";
                  const [targetNodeId, targetPoolUuid] = useBackend ? [null, null] : effectiveOvaPoolKey.split(":");
                  importOva.mutate(
                    { file: ovaFile, nodeId: targetNodeId, poolUuid: targetPoolUuid, onProgress: setOvaProgress },
                    {
                      onSuccess: (res) => {
                        toast({
                          title: t("storageNetwork.isos.ovaSuccessTitle"),
                          description: t(
                            res.image_state === "READY"
                              ? "storageNetwork.isos.ovaSuccessReadyDesc"
                              : "storageNetwork.isos.ovaSuccessDesc",
                            {
                              name: res.name,
                              vcpus: res.vcpus,
                              memoryMib: res.memory_mib,
                            }
                          ),
                        });
                        setOvaFile(null);
                        setOvaProgress(null);
                        setImportOvaOpen(false);
                      },
                      onError: (err) => {
                        toast({
                          variant: "destructive",
                          title: t("storageNetwork.isos.ovaErrorTitle"),
                          description:
                            err instanceof Error ? err.message : t("storageNetwork.isos.ovaErrorFallback"),
                          action: imageStorageToastAction(err, {
                            admin,
                            onNavigate,
                            onBeforeNavigate: () => setImportOvaOpen(false),
                            locale,
                          }),
                        });
                        setOvaProgress(null);
                      },
                    }
                  );
                }}
              >
                <ImageStorageNotice
                  admin={admin}
                  onNavigate={onNavigate}
                  onBeforeNavigate={() => setImportOvaOpen(false)}
                />
                <Field label={t("storageNetwork.isos.targetPoolLabel")}>
                  <ResourceSelect
                    value={effectiveOvaPoolKey}
                    onValueChange={setOvaPoolKey}
                    placeholder={t("storageNetwork.isos.targetPoolPlaceholder")}
                    title={t("storageNetwork.isos.targetPoolLabel")}
                    options={[
                      ...activePools.map((pool) => {
                        const key = `${pool.node_id}:${pool.pool_uuid}`;
                        return ({
                          value: key,
                          label: `${pool.node_name} · ${pool.name}${pool.shared ? ` · ${t("storageNetwork.pools.sharedBadge")}` : ""} (${formatBytes(pool.available_bytes)})`,
                          filters: { [t("workloads.colNode")]: pool.node_name },
                        });
                      }),
                      backendStoreConfigured ? { value: "__backend__", label: t("storageNetwork.isos.backendFallbackOption") } : null,
                    ]}
                  />
                </Field>
                <Input
                  type="file"
                  accept=".ova"
                  onChange={(e) => setOvaFile(e.target.files?.[0] ?? null)}
                />
                {ovaProgress ? (
                  <div className="space-y-1">
                    <p className="text-xs text-muted-foreground">{ovaProgress.label}</p>
                    <Progress value={(ovaProgress.fraction ?? 0.5) * 100} className="h-1.5" />
                  </div>
                ) : null}
                <DialogFooter className="pt-2">
                  <Button type="button" variant="outline" onClick={() => setImportOvaOpen(false)}>
                    {t("common.cancel")}
                  </Button>
                  <Button type="submit" disabled={!ovaFile || !effectiveOvaPoolKey || importOva.isPending}>
                    {t("storageNetwork.isos.importOva")}
                  </Button>
                </DialogFooter>
              </form>
            </DialogContent>
          </Dialog>
        </>
      ) : null}
    </div>
  );
}
