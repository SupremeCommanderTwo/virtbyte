"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import { Loader2, Search, Terminal, Upload } from "lucide-react";
import type { Project, VmItem, VmState } from "@/api/types";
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
import { useAdoptDiscoveredVm } from "@/queries/compute";
import { useInventoryVm, useInventoryVms } from "@/queries/inventory";
import { useNodes } from "@/queries/nodes";
import { CopyButton } from "../copy-button";
import { QueryErrorState } from "@/components/virtbyte/query-error-state";
import { EmptyState } from "../empty-state";
import { Field, ReviewGroup, ReviewRow } from "../form-bits";
import { useI18n } from "../i18n-provider";
import { SectionHeader } from "../section-header";
import { StatusBadge } from "../status-badge";

export function DiscoveredVmsSection({
  projects,
  onAdopted,
}: {
  projects: Project[];
  onAdopted: (projectId: string) => void;
}) {
  const { t, formatAge, formatAbsolute, formatBytes } = useI18n();
  const stateOptions = React.useMemo<Array<{ value: "all" | VmState; label: string }>>(
    () => [
      { value: "all", label: t("platformIdentity.discoveredVms.allStates") },
      { value: "running", label: t("status.running") },
      { value: "paused", label: t("status.paused") },
      { value: "stopped", label: t("status.stopped") },
      { value: "crashed", label: t("status.crashed") },
    ],
    [t]
  );
  const clustersQuery = useClusters();
  const [clusterId, setClusterId] = React.useState("all");
  const [nodeId, setNodeId] = React.useState("all");
  const [state, setState] = React.useState<"all" | VmState>("all");
  const [search, setSearch] = React.useState("");
  const [selectedVmId, setSelectedVmId] = React.useState<string | null>(null);
  const [adoptTarget, setAdoptTarget] = React.useState<VmItem | null>(null);

  const nodesQuery = useNodes(clusterId === "all" ? undefined : clusterId);
  const vmsQuery = useInventoryVms({
    clusterId: clusterId === "all" ? undefined : clusterId,
    nodeId: nodeId === "all" ? undefined : nodeId,
    state: state === "all" ? undefined : state,
    search: search.trim() || undefined,
  });

  const clusters = clustersQuery.data ?? [];
  const nodes = nodesQuery.data ?? [];
  const vms = React.useMemo(
    () => vmsQuery.data?.pages.flatMap((page) => page.items) ?? [],
    [vmsQuery.data]
  );

  return (
    <div className="space-y-5">
      <SectionHeader
        eyebrow={t("sections.eyebrows.discovery")}
        title={t("nav.sections.discovered-vms")}
        description={t("sections.descriptions.discovered-vms")}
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
            placeholder={t("platformIdentity.discoveredVms.searchPlaceholder")}
            className="pl-8"
          />
        </div>

        <ResourceSelect
          value={clusterId}
          onValueChange={(value) => {
            setClusterId(value);
            setNodeId("all");
          }}
          placeholder={t("platformIdentity.discoveredVms.allClusters")}
          options={[
            { value: "all", label: t("platformIdentity.discoveredVms.allClusters") },
            ...clusters.map((cluster) => ({ value: cluster.id, label: cluster.name })),
          ]}
        />

        <ResourceSelect
          value={nodeId}
          onValueChange={setNodeId}
          placeholder={t("platformIdentity.discoveredVms.allNodes")}
          options={[
            { value: "all", label: t("platformIdentity.discoveredVms.allNodes") },
            ...nodes.map((node) => ({
              value: node.id,
              label: node.name,
              filters: { [t("common.status")]: node.status, [t("nav.sections.clusters")]: node.cluster_name },
              keywords: [node.hostname ?? ""],
            })),
          ]}
        />

        <Select value={state} onValueChange={(v) => setState(v as "all" | VmState)}>
          <SelectTrigger>
            <SelectValue placeholder={t("platformIdentity.discoveredVms.allStates")} />
          </SelectTrigger>
          <SelectContent>
            {stateOptions.map((opt) => (
              <SelectItem key={opt.value} value={opt.value}>
                {opt.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      <Card>
        <CardHeader className="border-b pb-4">
          <CardTitle>{t("platformIdentity.discoveredVms.cardTitle")}</CardTitle>
          <CardDescription>{t("platformIdentity.discoveredVms.domainsLoaded", { count: vms.length })}</CardDescription>
        </CardHeader>
        <CardContent className="p-0">
          {vmsQuery.isError && <QueryErrorState query={vmsQuery} />}
          {vmsQuery.isError && vmsQuery.data === undefined ? null : vmsQuery.isLoading ? (
            <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground">
              <Loader2 className="size-4 animate-spin" aria-hidden="true" />
              {t("platformIdentity.discoveredVms.loadingInventory")}
            </div>
          ) : vms.length === 0 ? (
            <EmptyState
              icon={Terminal}
              title={t("platformIdentity.discoveredVms.emptyTitle")}
              description={t("platformIdentity.discoveredVms.emptyDesc")}
            />
          ) : (
            <>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="pl-6">{t("platformIdentity.discoveredVms.colDomain")}</TableHead>
                    <TableHead>{t("platformIdentity.discoveredVms.colHostCluster")}</TableHead>
                    <TableHead>{t("platformIdentity.discoveredVms.colSize")}</TableHead>
                    <TableHead>{t("platformIdentity.discoveredVms.colState")}</TableHead>
                    <TableHead>{t("platformIdentity.discoveredVms.colFirstSeen")}</TableHead>
                    <TableHead className="pr-6 text-right">{t("common.actions")}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {vms.map((vm) => (
                    <TableRow key={vm.id}>
                      <TableCell className="pl-6">
                        <div className="space-y-0.5">
                          <button
                            type="button"
                            onClick={() => setSelectedVmId(vm.id)}
                            className="cursor-pointer font-medium text-foreground hover:text-primary hover:underline underline-offset-4"
                          >
                            {vm.name}
                          </button>
                          <div className="flex items-center gap-1 font-mono text-[11px] text-muted-foreground">
                            <span>{vm.domain_uuid.slice(0, 8)}</span>
                            <CopyButton
                              value={vm.domain_uuid}
                              label={t("platformIdentity.discoveredVms.copyDomainUuid", { id: vm.domain_uuid })}
                            />
                          </div>
                        </div>
                      </TableCell>
                      <TableCell>
                        <div className="space-y-0.5">
                          <span className="text-sm text-foreground">{vm.node_name}</span>
                          <p className="text-xs text-muted-foreground">{vm.cluster_name}</p>
                        </div>
                      </TableCell>
                      <TableCell className="tabular-nums text-muted-foreground">
                        {vm.vcpus} {t("units.vcpu")} · {formatBytes(vm.memory_bytes)}
                      </TableCell>
                      <TableCell>
                        <div className="flex items-center gap-1.5">
                          <StatusBadge status={vm.state} />
                          {vm.stale ? <StatusBadge status="stale" /> : null}
                        </div>
                      </TableCell>
                      <TableCell
                        className="text-xs text-muted-foreground"
                        title={formatAbsolute(vm.first_seen_at_unix_ms)}
                      >
                        {formatAge(vm.first_seen_at_unix_ms)}
                      </TableCell>
                      <TableCell className="pr-6 text-right">
                        <div className="inline-flex items-center gap-1.5">
                          <Button variant="ghost" size="sm" onClick={() => setSelectedVmId(vm.id)}>
                            {t("platformIdentity.discoveredVms.inspect")}
                          </Button>
                          <Button
                            variant="outline"
                            size="sm"
                            disabled={projects.length === 0}
                            onClick={() => setAdoptTarget(vm)}
                            className="gap-1.5"
                          >
                            <Upload className="size-3.5" aria-hidden="true" />
                            {t("platformIdentity.discoveredVms.adopt")}
                          </Button>
                        </div>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>

              {vmsQuery.hasNextPage ? (
                <div className="flex justify-center border-t py-4">
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => vmsQuery.fetchNextPage()}
                    disabled={vmsQuery.isFetchingNextPage}
                  >
                    {vmsQuery.isFetchingNextPage
                      ? t("platformIdentity.discoveredVms.loadingMore")
                      : t("common.loadMore")}
                  </Button>
                </div>
              ) : null}
            </>
          )}
        </CardContent>
      </Card>

      <DiscoveredVmDetailSheet
        key={`detail-${selectedVmId ?? "closed"}`}
        vmId={selectedVmId}
        canAdopt={projects.length > 0}
        onAdopt={(vm) => {
          setSelectedVmId(null);
          setAdoptTarget(vm);
        }}
        onClose={() => setSelectedVmId(null)}
      />

      <AdoptVmDialog
        key={`adopt-${adoptTarget?.id ?? "closed"}`}
        vm={adoptTarget}
        projects={projects}
        onClose={() => setAdoptTarget(null)}
        onAdopted={onAdopted}
      />
    </div>
  );
}

function DiscoveredVmDetailSheet({
  vmId,
  canAdopt,
  onAdopt,
  onClose,
}: {
  vmId: string | null;
  canAdopt: boolean;
  onAdopt: (vm: VmItem) => void;
  onClose: () => void;
}) {
  const { t, formatAbsolute, formatBytes } = useI18n();
  const query = useInventoryVm(vmId ?? "");
  const vm = query.data;

  return (
    <Sheet open={Boolean(vmId)} onOpenChange={(open) => !open && onClose()}>
      <SheetContent side="right" className="w-full overflow-y-auto sm:max-w-lg">
        <SheetHeader>
          <div className="flex flex-wrap items-center gap-2">
            <SheetTitle>{vm?.name ?? t("platformIdentity.discoveredVms.sheetFallbackTitle")}</SheetTitle>
            {vm ? <StatusBadge status={vm.state} /> : null}
            {vm?.stale ? <StatusBadge status="stale" /> : null}
          </div>
          <SheetDescription className="font-mono text-xs">{vm?.domain_uuid ?? vmId ?? ""}</SheetDescription>
        </SheetHeader>

        {query.isLoading || !vm ? (
          <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin" aria-hidden="true" />
            {t("platformIdentity.discoveredVms.loadingDomain")}
          </div>
        ) : (
          <div className="space-y-5 p-6">
            <ReviewGroup title={t("platformIdentity.discoveredVms.domainInventory")}>
              <ReviewRow
                label={t("platformIdentity.discoveredVms.inventoryId")}
                value={
                  <span className="inline-flex items-center gap-1 font-mono text-xs">
                    {vm.id}
                    <CopyButton value={vm.id} label={t("platformIdentity.discoveredVms.copyInventoryUuid")} />
                  </span>
                }
              />
              <ReviewRow
                label={t("platformIdentity.discoveredVms.libvirtUuid")}
                value={
                  <span className="inline-flex items-center gap-1 font-mono text-xs">
                    {vm.domain_uuid}
                    <CopyButton
                      value={vm.domain_uuid}
                      label={t("platformIdentity.discoveredVms.copyDomainUuidLabel")}
                    />
                  </span>
                }
              />
              <ReviewRow label={t("platformIdentity.discoveredVms.cluster")} value={vm.cluster_name} />
              <ReviewRow label={t("platformIdentity.discoveredVms.hostNode")} value={vm.node_name} />
              <ReviewRow
                label={t("platformIdentity.discoveredVms.compute")}
                value={`${vm.vcpus} ${t("units.vcpu")} · ${formatBytes(vm.memory_bytes)}`}
              />
              <ReviewRow
                label={t("platformIdentity.discoveredVms.firstSeen")}
                value={formatAbsolute(vm.first_seen_at_unix_ms)}
              />
              <ReviewRow
                label={t("platformIdentity.discoveredVms.stateChanged")}
                value={formatAbsolute(vm.state_changed_at_unix_ms)}
              />
            </ReviewGroup>

            <Button className="w-full gap-1.5" disabled={!canAdopt} onClick={() => onAdopt(vm)}>
              <Upload className="size-4" aria-hidden="true" />
              {t("platformIdentity.discoveredVms.adoptIntoProject")}
            </Button>
          </div>
        )}
      </SheetContent>
    </Sheet>
  );
}

function AdoptVmDialog({
  vm,
  projects,
  onClose,
  onAdopted,
}: {
  vm: VmItem | null;
  projects: Project[];
  onClose: () => void;
  onAdopted: (projectId: string) => void;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const { adoptVm, isPending } = useAdoptDiscoveredVm();
  const [targetProjectId, setTargetProjectId] = React.useState(projects[0]?.id ?? "");

  if (!vm) return null;
  const projectId = targetProjectId || projects[0]?.id || "";

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!projectId || isPending) return;
    adoptVm(vm, projectId, () => {
      toast({
        title: t("platformIdentity.discoveredVms.toastAdoptedTitle"),
        description: t("platformIdentity.discoveredVms.toastAdoptedDesc", { name: vm.name }),
      });
      onClose();
      onAdopted(projectId);
    });
  };

  return (
    <Dialog open={Boolean(vm)} onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t("platformIdentity.discoveredVms.adoptDialogTitle", { name: vm.name })}</DialogTitle>
          <DialogDescription>
            {t("platformIdentity.discoveredVms.adoptDialogDesc", { uuid: vm.domain_uuid, node: vm.node_name })}
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={handleSubmit} className="space-y-4">
          <Field label={t("platformIdentity.discoveredVms.targetProjectLabel")} htmlFor="adopt-project" required>
            <ResourceSelect
              value={projectId}
              onValueChange={setTargetProjectId}
              id="adopt-project"
              placeholder={t("platformIdentity.discoveredVms.chooseProject")}
              title={t("platformIdentity.discoveredVms.targetProjectLabel")}
              options={projects.map((project) => ({ value: project.id, label: project.name }))}
            />
          </Field>
          <DialogFooter className="pt-2">
            <Button type="button" variant="outline" onClick={onClose}>
              {t("common.cancel")}
            </Button>
            <Button type="submit" disabled={!projectId || isPending}>
              {isPending
                ? t("platformIdentity.discoveredVms.adopting")
                : t("platformIdentity.discoveredVms.adoptIntoProject")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
