"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import { AlertTriangle, FolderOpen, HardDrive, Loader2, Plus, Search, Trash2 } from "lucide-react";
import type { DiskView, PoolItem } from "@/api/types";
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
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useToast } from "@/hooks/use-toast";
import { useClusters } from "@/queries/clusters";
import { useDisk, useInfiniteDisks } from "@/queries/compute";
import { useCleanupRetainedDisks } from "@/queries/management";
import { useNodes } from "@/queries/nodes";
import { useInfinitePools } from "@/queries/storage";
import { useImageStorageStatus } from "@/queries/storage-ops";
import { CopyButton } from "../copy-button";
import { DatastoreClustersPanel } from "../datastore-clusters-panel";
import { QueryErrorState } from "@/components/virtbyte/query-error-state";
import { EmptyState } from "../empty-state";
import { Field, ReviewGroup, ReviewRow } from "../form-bits";
import { FreeSpace } from "../free-space";
import { useI18n } from "../i18n-provider";
import { SectionHeader } from "../section-header";
import { StatusBadge } from "../status-badge";
import { CreateStoragePoolDialog, DatastoreBrowserSheet } from "../storage-ops-panels";
import type { SectionId } from "../types";

function renderTokens(template: string, nodes: Record<string, React.ReactNode>): React.ReactNode {
  return template.split(/(\{\w+\})/g).map((part, idx) => {
    const match = /^\{(\w+)\}$/.exec(part);
    if (match && match[1] in nodes) {
      return <React.Fragment key={idx}>{nodes[match[1]]}</React.Fragment>;
    }
    return part;
  });
}

export function StoragePoolsSection({ admin }: { admin: boolean }) {
  const { t } = useI18n();
  const imageStatusQuery = useImageStorageStatus();
  const clustersQuery = useClusters({ enabled: admin });
  const [clusterFilter, setClusterFilter] = React.useState("all");
  const [nodeFilter, setNodeFilter] = React.useState("all");
  const [poolTypeFilter, setPoolTypeFilter] = React.useState("all");
  const [search, setSearch] = React.useState("");
  const [createPoolOpen, setCreatePoolOpen] = React.useState(false);
  const [browsePool, setBrowsePool] = React.useState<PoolItem | null>(null);

  const nodesQuery = useNodes(clusterFilter === "all" ? undefined : clusterFilter, { enabled: admin });
  const poolsQuery = useInfinitePools(
    {
      clusterId: clusterFilter === "all" ? undefined : clusterFilter,
      nodeId: nodeFilter === "all" ? undefined : nodeFilter,
      type: poolTypeFilter === "all" ? undefined : poolTypeFilter,
    },
    { refetchInterval: 10_000, enabled: admin }
  );

  const clusters = clustersQuery.data ?? [];
  const nodes = nodesQuery.data ?? [];
  const pools = React.useMemo(
    () => poolsQuery.data?.pages.flatMap((page) => page.items) ?? [],
    [poolsQuery.data]
  );

  const poolTypes = React.useMemo(() => {
    const types = new Set(["dir", "fs", "netfs", "logical", "iscsi", "scsi", "mpath", "rbd", "zfs"]);
    for (const pool of pools) types.add(pool.type);
    return Array.from(types);
  }, [pools]);

  const filteredPools = React.useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return pools;
    return pools.filter(
      (pool) =>
        pool.name.toLowerCase().includes(q) ||
        pool.node_name.toLowerCase().includes(q) ||
        (pool.target_path ?? "").toLowerCase().includes(q) ||
        pool.pool_uuid.toLowerCase().includes(q)
    );
  }, [pools, search]);

  const unreachablePools = React.useMemo(
    () => filteredPools.filter((pool) => pool.state !== "running" || pool.stale),
    [filteredPools]
  );
  const showContainerUnreachableWarning =
    Boolean(imageStatusQuery.data?.running_in_container) && unreachablePools.length > 0;

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.storage")}
        title={t("nav.sections.storage")}
        description={t("sections.descriptions.storage")}
        actions={
          admin ? (
            <Button onClick={() => setCreatePoolOpen(true)} className="gap-1.5">
              <Plus className="size-4" aria-hidden="true" />
              {t("storageNetwork.pools.addPool")}
            </Button>
          ) : null
        }
      />

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <div className="relative">
          <Search
            className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground"
            aria-hidden="true"
          />
          <Input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder={t("storageNetwork.pools.filterPlaceholder")}
            className="pl-8"
          />
        </div>

        <ResourceSelect
          value={clusterFilter}
          onValueChange={(value) => {
            setClusterFilter(value);
            setNodeFilter("all");
          }}
          placeholder={t("storageNetwork.pools.allClusters")}
          options={[
            { value: "all", label: t("storageNetwork.pools.allClusters") },
            ...clusters.map((cluster) => ({ value: cluster.id, label: cluster.name })),
          ]}
        />

        <ResourceSelect
          value={nodeFilter}
          onValueChange={setNodeFilter}
          placeholder={t("storageNetwork.pools.allNodes")}
          options={[
            { value: "all", label: t("storageNetwork.pools.allNodes") },
            ...nodes.map((node) => ({
              value: node.id,
              label: node.name,
              filters: { [t("common.status")]: node.status, [t("nav.sections.clusters")]: node.cluster_name },
              keywords: [node.hostname ?? ""],
            })),
          ]}
        />

        <Select value={poolTypeFilter} onValueChange={setPoolTypeFilter}>
          <SelectTrigger>
            <SelectValue placeholder={t("storageNetwork.pools.allPoolTypes")} />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">{t("storageNetwork.pools.allPoolTypes")}</SelectItem>
            {poolTypes.map((type) => (
              <SelectItem key={type} value={type}>
                {t("storageNetwork.pools.typeOption", { type })}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      {showContainerUnreachableWarning ? (
        <Alert className="border-status-warning/40 bg-status-warning/10 text-status-warning [&>svg]:text-status-warning">
          <AlertTriangle className="size-4" aria-hidden="true" />
          <AlertTitle className="text-xs font-semibold">
            {t("storageNetwork.pools.containerUnreachableTitle")}
          </AlertTitle>
          <AlertDescription className="text-xs">
            {t("storageNetwork.pools.containerUnreachableDesc", {
              count: unreachablePools.length,
              names: unreachablePools.map((pool) => pool.name).join(", "),
            })}
          </AlertDescription>
        </Alert>
      ) : null}

      <Card>
        <CardHeader className="border-b pb-4">
          <CardTitle>{t("storageNetwork.pools.cardTitle")}</CardTitle>
          <CardDescription>{t("storageNetwork.pools.cardDescription")}</CardDescription>
        </CardHeader>
        <CardContent className="p-0">
          {poolsQuery.isError && <QueryErrorState query={poolsQuery} />}
          {poolsQuery.isError && poolsQuery.data === undefined ? null : poolsQuery.isLoading ? (
            <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground">
              <Loader2 className="size-4 animate-spin" aria-hidden="true" />
              {t("storageNetwork.pools.loading")}
            </div>
          ) : filteredPools.length === 0 ? (
            <EmptyState
              icon={HardDrive}
              title={t("storageNetwork.pools.emptyTitle")}
              description={t("storageNetwork.pools.emptyDescription")}
            />
          ) : (
            <>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="pl-6">{t("storageNetwork.pools.colPool")}</TableHead>
                    <TableHead>{t("storageNetwork.pools.colHost")}</TableHead>
                    <TableHead>{t("storageNetwork.pools.colTypePath")}</TableHead>
                    <TableHead>{t("storageNetwork.pools.colState")}</TableHead>
                    <TableHead>{t("storageNetwork.pools.colFreeSpace")}</TableHead>
                    <TableHead className="pr-6 text-right">{t("storageNetwork.pools.colBrowse")}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {filteredPools.map((pool) => (
                    <TableRow key={pool.id}>
                      <TableCell className="pl-6">
                        <div className="space-y-0.5">
                          <div className="flex items-center gap-1.5">
                            <span className="font-medium text-foreground">{pool.name}</span>
                            {pool.shared ? (
                              <Badge variant="secondary" className="text-[10px]">
                                {t("storageNetwork.pools.sharedBadge")}
                              </Badge>
                            ) : null}
                            <CopyButton
                              value={pool.pool_uuid}
                              label={t("storageNetwork.pools.copyUuid", { uuid: pool.pool_uuid })}
                            />
                          </div>
                          <p className="text-xs text-muted-foreground">
                            {pool.shared_key ? `${pool.cluster_name} · ${pool.shared_key}` : pool.cluster_name}
                          </p>
                        </div>
                      </TableCell>
                      <TableCell className="text-muted-foreground">{pool.node_name}</TableCell>
                      <TableCell>
                        <div className="space-y-0.5">
                          <Badge variant="outline" className="font-mono text-[11px]">
                            {pool.type}
                          </Badge>
                          {pool.target_path ? (
                            <p className="font-mono text-[11px] text-muted-foreground">{pool.target_path}</p>
                          ) : null}
                        </div>
                      </TableCell>
                      <TableCell>
                        <div className="flex items-center gap-1.5">
                          <StatusBadge status={pool.state} />
                          {pool.stale ? <StatusBadge status="stale" /> : null}
                        </div>
                      </TableCell>
                      <TableCell>
                        <FreeSpace
                          freeBytes={pool.available_bytes}
                          capacityBytes={pool.capacity_bytes}
                          healthy={pool.state === "running" && !pool.stale}
                        />
                      </TableCell>
                      <TableCell className="pr-6 text-right">
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={() => setBrowsePool(pool)}
                          className="gap-1.5"
                        >
                          <FolderOpen className="size-3.5" aria-hidden="true" />
                          {t("storageNetwork.pools.volumesButton")}
                        </Button>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>

              {poolsQuery.hasNextPage ? (
                <div className="flex justify-center border-t py-4">
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => poolsQuery.fetchNextPage()}
                    disabled={poolsQuery.isFetchingNextPage}
                  >
                    {poolsQuery.isFetchingNextPage
                      ? t("storageNetwork.pools.loadingMore")
                      : t("storageNetwork.pools.loadMore")}
                  </Button>
                </div>
              ) : null}
            </>
          )}
        </CardContent>
      </Card>

      {admin ? (
        <CreateStoragePoolDialog
          open={createPoolOpen}
          onOpenChange={setCreatePoolOpen}
          nodes={nodes}
          clusters={clusters}
        />
      ) : null}

      <DatastoreClustersPanel admin={admin} pools={pools} clusters={clusters} />

      <DatastoreBrowserSheet pool={browsePool} onClose={() => setBrowsePool(null)} />
    </div>
  );
}

export function DisksSection({
  projectId,
  projectName: _projectName,
  admin,
  permissions = [],
  currentUserId = null,
  onNavigate,
}: {
  projectId: string;
  projectName: string;
  admin: boolean;
  permissions?: readonly string[];
  currentUserId?: string | null;
  onNavigate: (section: SectionId) => void;
}) {
  const { t, formatAge, formatBytes } = useI18n();
  const canProvision = admin || permissions.includes("vm.provision");
  const [cleanupDisk, setCleanupDisk] = React.useState<DiskView | null>(null);
  const [selectedDiskId, setSelectedDiskId] = React.useState<string | null>(null);
  const disksQuery = useInfiniteDisks(projectId);

  const disks = React.useMemo(
    () => disksQuery.data?.pages.flatMap((page) => page.items) ?? [],
    [disksQuery.data]
  );

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.storage")}
        title={t("nav.sections.disks")}
        description={t("sections.descriptions.disks")}
        actions={
          canProvision ? (
            <Button onClick={() => onNavigate("workloads")} className="gap-1.5">
              <Plus className="size-4" aria-hidden="true" />
              {t("workloads.newVm")}
            </Button>
          ) : null
        }
      />

      <Card>
        <CardHeader className="border-b pb-4">
          <CardTitle>{t("storageNetwork.disks.cardTitle")}</CardTitle>
          <CardDescription>{t("storageNetwork.disks.cardDescription")}</CardDescription>
        </CardHeader>
        <CardContent className="p-0">
          {disksQuery.isError && <QueryErrorState query={disksQuery} />}
          {disksQuery.isError && disksQuery.data === undefined ? null : disksQuery.isLoading ? (
            <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground">
              <Loader2 className="size-4 animate-spin" aria-hidden="true" />
              {t("storageNetwork.disks.loading")}
            </div>
          ) : disks.length === 0 ? (
            <EmptyState
              icon={HardDrive}
              title={t("storageNetwork.disks.emptyTitle")}
              description={t("storageNetwork.disks.emptyDescription")}
            />
          ) : (
            <>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="pl-6">{t("storageNetwork.disks.colVolume")}</TableHead>
                    <TableHead>{t("storageNetwork.disks.colVm")}</TableHead>
                    <TableHead>{t("storageNetwork.disks.colOwner")}</TableHead>
                    <TableHead>{t("storageNetwork.disks.colRoleSlot")}</TableHead>
                    <TableHead>{t("storageNetwork.disks.colCapacity")}</TableHead>
                    <TableHead>{t("storageNetwork.disks.colState")}</TableHead>
                    <TableHead className="pr-6 text-right">{t("storageNetwork.disks.colCleanup")}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {disks.map((disk) => {
                    const canCleanup =
                      admin && disk.state === "RETAINED" && disk.vm_deleted && !disk.cleanup_retired && !disk.attached_vm_id;
                    return (
                      <TableRow key={disk.id}>
                        <TableCell className="pl-6">
                          <div className="space-y-0.5">
                            <button
                              type="button"
                              onClick={() => setSelectedDiskId(disk.id)}
                              className="cursor-pointer font-mono text-xs font-medium text-foreground hover:text-primary hover:underline underline-offset-4"
                            >
                              {disk.volume_name}
                            </button>
                            <p className="text-[11px] text-muted-foreground">{formatAge(disk.created_at_unix_ms)}</p>
                          </div>
                        </TableCell>
                        <TableCell>
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="text-sm text-foreground">{disk.vm_name}</span>
                            {disk.vm_deleted ? <Badge variant="outline">{t("storageNetwork.disks.badgeDeleted")}</Badge> : null}
                            {disk.retention_verified ? (
                              <Badge variant="secondary">{t("storageNetwork.disks.badgeRetentionVerified")}</Badge>
                            ) : null}
                            {disk.attached_vm_id ? (
                              <Badge variant="secondary">{t("storageNetwork.disks.badgeReattached")}</Badge>
                            ) : null}
                            {disk.cleanup_retired ? (
                              <Badge variant="outline">{t("storageNetwork.disks.badgeCleanupRetired")}</Badge>
                            ) : null}
                          </div>
                        </TableCell>
                        <TableCell>
                          <div className="flex items-center gap-1.5 text-xs">
                            <span className="text-foreground">
                              {disk.owner_display_name ??
                                (disk.owner_user_id ? disk.owner_user_id.slice(0, 8) : t("storageNetwork.disks.ownerPlatform"))}
                            </span>
                            {currentUserId != null && disk.owner_user_id === currentUserId ? (
                              <Badge variant="secondary" className="text-[10px]">
                                {t("storageNetwork.disks.badgeYou")}
                              </Badge>
                            ) : null}
                          </div>
                        </TableCell>
                        <TableCell className="text-xs text-muted-foreground">
                          {t("storageNetwork.disks.roleSlotEpoch", {
                            role: disk.role,
                            slot: disk.slot,
                            epoch: disk.attachment_epoch,
                          })}
                        </TableCell>
                        <TableCell className="tabular-nums text-muted-foreground">
                          {formatBytes(disk.capacity_bytes)}
                        </TableCell>
                        <TableCell>
                          <StatusBadge status={disk.state} />
                        </TableCell>
                        <TableCell className="pr-6 text-right">
                          {canCleanup ? (
                            <Button
                              variant="outline"
                              size="sm"
                              onClick={() => setCleanupDisk(disk)}
                              className="gap-1.5 text-destructive hover:text-destructive"
                            >
                              <Trash2 className="size-3.5" aria-hidden="true" />
                              {t("storageNetwork.disks.deleteRetained")}
                            </Button>
                          ) : disk.cleanup_retired ? (
                            <span className="text-xs text-muted-foreground">{t("storageNetwork.disks.fencedByReuse")}</span>
                          ) : (
                            <span className="text-xs text-muted-foreground">—</span>
                          )}
                        </TableCell>
                      </TableRow>
                    );
                  })}
                </TableBody>
              </Table>

              {disksQuery.hasNextPage ? (
                <div className="flex justify-center border-t py-4">
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => disksQuery.fetchNextPage()}
                    disabled={disksQuery.isFetchingNextPage}
                  >
                    {disksQuery.isFetchingNextPage
                      ? t("storageNetwork.pools.loadingMore")
                      : t("storageNetwork.disks.loadMore")}
                  </Button>
                </div>
              ) : null}
            </>
          )}
        </CardContent>
      </Card>

      <CleanupRetainedDialog
        key={cleanupDisk?.id ?? "closed"}
        projectId={projectId}
        disk={cleanupDisk}
        onClose={() => setCleanupDisk(null)}
      />

      <DiskDetailSheet
        key={selectedDiskId ?? "disk-closed"}
        projectId={projectId}
        diskId={selectedDiskId}
        onClose={() => setSelectedDiskId(null)}
      />
    </div>
  );
}

function DiskDetailSheet({
  projectId,
  diskId,
  onClose,
}: {
  projectId: string;
  diskId: string | null;
  onClose: () => void;
}) {
  const { t, formatAbsolute, formatBytes } = useI18n();
  const query = useDisk(projectId, diskId ?? "");
  const disk = query.data;

  return (
    <Sheet open={Boolean(diskId)} onOpenChange={(open) => !open && onClose()}>
      <SheetContent side="right" className="w-full overflow-y-auto sm:max-w-lg">
        <SheetHeader>
          <div className="flex flex-wrap items-center gap-2">
            <SheetTitle className="font-mono text-base">
              {disk?.volume_name ?? t("storageNetwork.diskDetail.titleFallback")}
            </SheetTitle>
            {disk ? <StatusBadge status={disk.state} /> : null}
          </div>
          <SheetDescription className="font-mono text-xs">{diskId ?? ""}</SheetDescription>
        </SheetHeader>
        {query.isLoading || !disk ? (
          <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin" aria-hidden="true" />
            {t("storageNetwork.diskDetail.loading")}
          </div>
        ) : (
          <div className="space-y-5 p-6">
            <ReviewGroup title={t("storageNetwork.diskDetail.ownershipTitle")}>
              <ReviewRow label={t("storageNetwork.diskDetail.diskId")} value={<code className="text-xs">{disk.id}</code>} />
              <ReviewRow
                label={t("storageNetwork.diskDetail.originVm")}
                value={<span className="text-xs">{disk.vm_name} ({disk.origin_vm_id.slice(0, 8)})</span>}
              />
              <ReviewRow
                label={t("storageNetwork.diskDetail.roleSlotLabel")}
                value={t("storageNetwork.diskDetail.roleSlotValue", { role: disk.role, slot: disk.slot })}
              />
              <ReviewRow label={t("storageNetwork.diskDetail.capacity")} value={formatBytes(disk.capacity_bytes)} />
              <ReviewRow label={t("storageNetwork.diskDetail.attachmentEpoch")} value={disk.attachment_epoch} />
              <ReviewRow label={t("storageNetwork.diskDetail.created")} value={formatAbsolute(disk.created_at_unix_ms)} />
            </ReviewGroup>
            <ReviewGroup title={t("storageNetwork.diskDetail.retentionTitle")}>
              <ReviewRow
                label={t("storageNetwork.diskDetail.retentionReceipt")}
                value={disk.retention_verified ? t("storageNetwork.diskDetail.verified") : t("storageNetwork.diskDetail.none")}
              />
              <ReviewRow
                label={t("storageNetwork.diskDetail.cleanupFence")}
                value={
                  disk.cleanup_retired
                    ? t("storageNetwork.diskDetail.permanentlyRetired")
                    : t("storageNetwork.diskDetail.allowed")
                }
              />
              <ReviewRow
                label={t("storageNetwork.diskDetail.currentHolderVm")}
                value={
                  disk.attached_vm_id
                    ? t("storageNetwork.diskDetail.holderValue", {
                        vmId: disk.attached_vm_id,
                        slot: disk.attached_slot ?? "?",
                        state: disk.attachment_state ?? "",
                      })
                    : t("storageNetwork.diskDetail.detachedIdle")
                }
              />
            </ReviewGroup>
          </div>
        )}
      </SheetContent>
    </Sheet>
  );
}

function CleanupRetainedDialog({
  projectId,
  disk,
  onClose,
}: {
  projectId: string;
  disk: DiskView | null;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const cleanup = useCleanupRetainedDisks(projectId);
  const [confirmationName, setConfirmationName] = React.useState("");

  if (!disk) return null;
  const matches = confirmationName.trim() === disk.vm_name;

  const handleConfirm = (e: React.FormEvent) => {
    e.preventDefault();
    if (!matches || cleanup.isPending) return;
    cleanup.mutate(
      { disk, confirmationName: confirmationName.trim() },
      {
        onSuccess: () => {
          toast({
            title: t("storageNetwork.diskCleanup.queuedTitle"),
            description: t("storageNetwork.diskCleanup.queuedDesc", { vmName: disk.vm_name }),
          });
          onClose();
        },
        onError: (error) => {
          toast({
            variant: "destructive",
            title: t("storageNetwork.diskCleanup.refusedTitle"),
            description: error instanceof Error ? error.message : t("storageNetwork.diskCleanup.refusedDescFallback"),
          });
        },
      }
    );
  };

  return (
    <Dialog open={Boolean(disk)} onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t("storageNetwork.diskCleanup.dialogTitle", { vmName: disk.vm_name })}</DialogTitle>
          <DialogDescription>
            {renderTokens(t("storageNetwork.diskCleanup.dialogDesc"), {
              vmName: <span className="font-mono font-semibold text-foreground">{disk.vm_name}</span>,
            })}
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={handleConfirm} className="space-y-4">
          <Field label={t("storageNetwork.diskCleanup.confirmLabel")} htmlFor="cleanup-confirm" required>
            <Input
              id="cleanup-confirm"
              value={confirmationName}
              onChange={(e) => setConfirmationName(e.target.value)}
              placeholder={disk.vm_name}
            />
          </Field>
          <DialogFooter className="pt-2">
            <Button type="button" variant="outline" onClick={onClose}>
              {t("common.cancel")}
            </Button>
            <Button type="submit" variant="destructive" disabled={!matches || cleanup.isPending}>
              {cleanup.isPending ? t("storageNetwork.diskCleanup.queuing") : t("storageNetwork.diskCleanup.submit")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
