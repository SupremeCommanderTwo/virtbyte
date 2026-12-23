"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import { Network, Pencil, Plus, RefreshCw, Shield, Sliders, Trash2 } from "lucide-react";
import type {
  DistributedPortGroupView,
  DistributedSwitchView,
  VdsSwitchType,
  VdsVlanMode,
} from "@/api/types";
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
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useToast } from "@/hooks/use-toast";
import { useClusters } from "@/queries/clusters";
import {
  useCreateDistributedSwitch,
  useCreatePortGroup,
  useDeleteDistributedSwitch,
  useDeletePortGroup,
  useDistributedSwitches,
  useReconcileDistributedSwitch,
  useUpdateDistributedSwitch,
  useUpdatePortGroup,
} from "@/queries/vds";
import { QueryErrorState } from "@/components/virtbyte/query-error-state";
import { EmptyState } from "../empty-state";
import { CheckboxRow, Field } from "../form-bits";
import { useI18n } from "../i18n-provider";
import { SectionHeader } from "../section-header";
import { StatusBadge } from "../status-badge";

function renderTokens(template: string, nodes: Record<string, React.ReactNode>): React.ReactNode {
  return template.split(/(\{\w+\})/g).map((part, idx) => {
    const match = /^\{(\w+)\}$/.exec(part);
    if (match && match[1] in nodes) {
      return <React.Fragment key={idx}>{nodes[match[1]]}</React.Fragment>;
    }
    return part;
  });
}

function parseTrunkList(text: string): number[] {
  return text
    .split(",")
    .map((part) => Number.parseInt(part.trim(), 10))
    .filter((num) => Number.isInteger(num) && num >= 1 && num <= 4094);
}

function optionalInt(text: string): number | null {
  const trimmed = text.trim();
  if (!trimmed) return null;
  const parsed = Number.parseInt(trimmed, 10);
  return Number.isNaN(parsed) ? null : parsed;
}

export function VdsSection({ admin }: { admin: boolean }) {
  const { t, formatAbsolute } = useI18n();
  const { toast } = useToast();
  const switchesQuery = useDistributedSwitches();
  const clustersQuery = useClusters({ enabled: admin });

  const switchTypes = React.useMemo<{ value: VdsSwitchType; label: string }[]>(
    () => [
      { value: "bridge", label: t("storageNetwork.vds.typeBridge") },
      { value: "openvswitch", label: t("storageNetwork.vds.typeOvs") },
      { value: "isolated", label: t("storageNetwork.vds.typeIsolated") },
      { value: "nat", label: t("storageNetwork.vds.typeNat") },
    ],
    [t]
  );

  const createSwitch = useCreateDistributedSwitch();
  const updateSwitch = useUpdateDistributedSwitch();
  const deleteSwitch = useDeleteDistributedSwitch();
  const createPg = useCreatePortGroup();
  const updatePg = useUpdatePortGroup();
  const deletePg = useDeletePortGroup();
  const reconcile = useReconcileDistributedSwitch();

  const switches = React.useMemo(() => switchesQuery.data ?? [], [switchesQuery.data]);
  const clusters = React.useMemo(() => clustersQuery.data ?? [], [clustersQuery.data]);
  const [selectedSwitchId, setSelectedSwitchId] = React.useState("");
  const activeSwitch = (selectedSwitchId ? switches.find((s) => s.id === selectedSwitchId) : switches[0]) ?? switches[0] ?? null;

  const [switchOpen, setSwitchOpen] = React.useState(false);
  const [editingSwitch, setEditingSwitch] = React.useState<DistributedSwitchView | null>(null);
  const [swClusterId, setSwClusterId] = React.useState("");
  const [swName, setSwName] = React.useState("");
  const [swDesc, setSwDesc] = React.useState("");
  const [swType, setSwType] = React.useState<VdsSwitchType>("bridge");
  const [swBridge, setSwBridge] = React.useState("br-dvs0");
  const [swUplink, setSwUplink] = React.useState("");
  const [swMtu, setSwMtu] = React.useState("1500");
  const [swPromisc, setSwPromisc] = React.useState(false);
  const [swForged, setSwForged] = React.useState(false);
  const [swMacChanges, setSwMacChanges] = React.useState(false);

  const [pgOpen, setPgOpen] = React.useState(false);
  const [editingPg, setEditingPg] = React.useState<DistributedPortGroupView | null>(null);
  const [pgName, setPgName] = React.useState("");
  const [pgDefault, setPgDefault] = React.useState(false);
  const [pgVlanMode, setPgVlanMode] = React.useState<VdsVlanMode>("access");
  const [pgVlanId, setPgVlanId] = React.useState("100");
  const [pgTrunkVlans, setPgTrunkVlans] = React.useState("100, 200");
  const [pgNativeVlan, setPgNativeVlan] = React.useState("");
  const [pgInAvg, setPgInAvg] = React.useState("");
  const [pgInPeak, setPgInPeak] = React.useState("");
  const [pgInBurst, setPgInBurst] = React.useState("");
  const [pgOutAvg, setPgOutAvg] = React.useState("");
  const [pgOutPeak, setPgOutPeak] = React.useState("");
  const [pgOutBurst, setPgOutBurst] = React.useState("");

  const openCreateSwitch = () => {
    setEditingSwitch(null);
    setSwClusterId(clusters[0]?.id ?? "");
    setSwName("");
    setSwDesc("");
    setSwType("bridge");
    setSwBridge("br-dvs0");
    setSwUplink("");
    setSwMtu("1500");
    setSwPromisc(false);
    setSwForged(false);
    setSwMacChanges(false);
    setSwitchOpen(true);
  };

  const openEditSwitch = (sw: DistributedSwitchView) => {
    setEditingSwitch(sw);
    setSwClusterId(sw.cluster_id);
    setSwName(sw.name);
    setSwDesc(sw.description ?? "");
    setSwType(sw.switch_type as VdsSwitchType);
    setSwBridge(sw.bridge_name);
    setSwUplink(sw.uplink_bond ?? "");
    setSwMtu(String(sw.mtu));
    setSwPromisc(sw.promiscuous_mode);
    setSwForged(sw.forged_transmits);
    setSwMacChanges(sw.mac_changes);
    setSwitchOpen(true);
  };

  const openCreatePg = () => {
    setEditingPg(null);
    setPgName("");
    setPgDefault(false);
    setPgVlanMode("access");
    setPgVlanId("100");
    setPgTrunkVlans("100, 200");
    setPgNativeVlan("");
    setPgInAvg("");
    setPgInPeak("");
    setPgInBurst("");
    setPgOutAvg("");
    setPgOutPeak("");
    setPgOutBurst("");
    setPgOpen(true);
  };

  const openEditPg = (pg: DistributedPortGroupView) => {
    setEditingPg(pg);
    setPgName(pg.name);
    setPgDefault(pg.is_default);
    setPgVlanMode((pg.vlan_mode as VdsVlanMode) ?? "none");
    setPgVlanId(pg.vlan_id != null ? String(pg.vlan_id) : "");
    setPgTrunkVlans((pg.trunk_vlans ?? []).join(", "));
    setPgNativeVlan(pg.native_vlan_id != null ? String(pg.native_vlan_id) : "");
    setPgInAvg(pg.ingress_avg_kbps != null ? String(pg.ingress_avg_kbps) : "");
    setPgInPeak(pg.ingress_peak_kbps != null ? String(pg.ingress_peak_kbps) : "");
    setPgInBurst(pg.ingress_burst_kib != null ? String(pg.ingress_burst_kib) : "");
    setPgOutAvg(pg.egress_avg_kbps != null ? String(pg.egress_avg_kbps) : "");
    setPgOutPeak(pg.egress_peak_kbps != null ? String(pg.egress_peak_kbps) : "");
    setPgOutBurst(pg.egress_burst_kib != null ? String(pg.egress_burst_kib) : "");
    setPgOpen(true);
  };

  const handleSaveSwitch = (e: React.FormEvent) => {
    e.preventDefault();
    const mtu = Number.parseInt(swMtu, 10) || 1500;
    if (editingSwitch) {
      updateSwitch.mutate(
        {
          switchId: editingSwitch.id,
          body: {
            description: swDesc.trim() || null,
            bridge_name: swBridge.trim(),
            uplink_bond: swUplink.trim() || null,
            mtu,
            promiscuous_mode: swPromisc,
            forged_transmits: swForged,
            mac_changes: swMacChanges,
          },
        },
        {
          onSuccess: () => {
            setSwitchOpen(false);
            toast({
              title: t("storageNetwork.vds.updatedTitle"),
              description: t("storageNetwork.vds.reconcileHintDesc"),
            });
          },
          onError: (err) =>
            toast({
              variant: "destructive",
              title: t("storageNetwork.vds.updateErrorTitle"),
              description: err instanceof Error ? err.message : t("storageNetwork.vds.updateErrorFallback"),
            }),
        }
      );
      return;
    }

    const clusterId = swClusterId || clusters[0]?.id || "";
    createSwitch.mutate(
      {
        cluster_id: clusterId,
        name: swName.trim(),
        description: swDesc.trim() || null,
        switch_type: swType,
        bridge_name: swBridge.trim(),
        uplink_bond: swUplink.trim() || null,
        mtu,
        promiscuous_mode: swPromisc,
        forged_transmits: swForged,
        mac_changes: swMacChanges,
        reconcile_immediately: true,
      },
      {
        onSuccess: (created) => {
          setSelectedSwitchId(created.id);
          setSwitchOpen(false);
          toast({ title: t("storageNetwork.vds.createdTitle"), description: created.name });
        },
        onError: (err) =>
          toast({
            variant: "destructive",
            title: t("storageNetwork.vds.createErrorTitle"),
            description: err instanceof Error ? err.message : t("storageNetwork.vds.createErrorFallback"),
          }),
      }
    );
  };

  const handleSavePg = (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeSwitch) return;

    const vlanId = pgVlanMode === "access" ? optionalInt(pgVlanId) : null;
    const trunkVlans = pgVlanMode === "trunk" ? parseTrunkList(pgTrunkVlans) : [];
    const nativeVlanId = pgVlanMode === "trunk" ? optionalInt(pgNativeVlan) : null;

    if (editingPg) {
      updatePg.mutate(
        {
          switchId: activeSwitch.id,
          portgroupId: editingPg.id,
          body: {
            is_default: pgDefault,
            vlan_mode: pgVlanMode,
            vlan_id: vlanId,
            trunk_vlans: trunkVlans,
            native_vlan_id: nativeVlanId,
            clear_vlan: pgVlanMode === "none",
            ingress_avg_kbps: optionalInt(pgInAvg),
            ingress_peak_kbps: optionalInt(pgInPeak),
            ingress_burst_kib: optionalInt(pgInBurst),
            egress_avg_kbps: optionalInt(pgOutAvg),
            egress_peak_kbps: optionalInt(pgOutPeak),
            egress_burst_kib: optionalInt(pgOutBurst),
            clear_qos: !pgInAvg && !pgInPeak && !pgInBurst && !pgOutAvg && !pgOutPeak && !pgOutBurst,
          },
        },
        {
          onSuccess: () => {
            setPgOpen(false);
            toast({
              title: t("storageNetwork.vds.pgUpdatedTitle"),
              description: t("storageNetwork.vds.reconcileHintDesc"),
            });
          },
          onError: (err) =>
            toast({
              variant: "destructive",
              title: t("storageNetwork.vds.updateErrorTitle"),
              description: err instanceof Error ? err.message : t("storageNetwork.vds.pgUpdateErrorFallback"),
            }),
        }
      );
      return;
    }

    createPg.mutate(
      {
        switchId: activeSwitch.id,
        body: {
          name: pgName.trim(),
          is_default: pgDefault,
          vlan_mode: pgVlanMode,
          vlan_id: vlanId,
          trunk_vlans: trunkVlans,
          native_vlan_id: nativeVlanId,
          ingress_avg_kbps: optionalInt(pgInAvg),
          ingress_peak_kbps: optionalInt(pgInPeak),
          ingress_burst_kib: optionalInt(pgInBurst),
          egress_avg_kbps: optionalInt(pgOutAvg),
          egress_peak_kbps: optionalInt(pgOutPeak),
          egress_burst_kib: optionalInt(pgOutBurst),
        },
      },
      {
        onSuccess: (pg) => {
          setPgOpen(false);
          toast({ title: t("storageNetwork.vds.pgAddedTitle"), description: pg.name });
        },
        onError: (err) =>
          toast({
            variant: "destructive",
            title: t("storageNetwork.vds.pgAddErrorTitle"),
            description: err instanceof Error ? err.message : t("storageNetwork.vds.pgAddErrorFallback"),
          }),
      }
    );
  };

  const policyState = (accepted: boolean) =>
    accepted ? t("storageNetwork.vds.policyAccept") : t("storageNetwork.vds.policyReject");

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.networking")}
        title={t("nav.sections.vds")}
        description={t("sections.descriptions.vds")}
        actions={
          admin ? (
            <Button type="button" size="sm" onClick={openCreateSwitch}>
              <Plus className="size-3.5" aria-hidden="true" />
              {t("storageNetwork.vds.newSwitch")}
            </Button>
          ) : null
        }
      />

      {switchesQuery.isError && <QueryErrorState query={switchesQuery} />}
      {switchesQuery.isError && switchesQuery.data === undefined ? null : switches.length === 0 && !switchesQuery.isPending ? (
        <EmptyState
          icon={Network}
          title={t("storageNetwork.vds.emptyTitle")}
          description={t("storageNetwork.vds.emptyDescription")}
          action={
            admin ? (
              <Button type="button" size="sm" onClick={openCreateSwitch}>
                <Plus className="size-3.5" aria-hidden="true" />
                {t("storageNetwork.vds.createSwitchAction")}
              </Button>
            ) : undefined
          }
        />
      ) : (
        <div className="grid gap-6 lg:grid-cols-12">
          <Card className="lg:col-span-4">
            <CardHeader>
              <CardTitle className="text-base">
                {t("storageNetwork.vds.clusterSwitchesTitle", { count: switches.length })}
              </CardTitle>
              <CardDescription>{t("storageNetwork.vds.clusterSwitchesDesc")}</CardDescription>
            </CardHeader>
            <CardContent className="space-y-2">
              {switches.map((sw) => {
                const selected = activeSwitch?.id === sw.id;
                const syncedHosts = (sw.host_states ?? []).filter((h) => h.in_sync).length;
                const totalHosts = (sw.host_states ?? []).length;
                return (
                  <button
                    key={sw.id}
                    type="button"
                    className={`w-full rounded-lg border p-3 text-left transition-colors ${
                      selected ? "border-primary bg-primary/5" : "hover:bg-muted/40"
                    }`}
                    onClick={() => setSelectedSwitchId(sw.id)}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate text-sm font-semibold">{sw.name}</span>
                      <Badge variant="outline">v{sw.version}</Badge>
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
                      <Badge variant="secondary" className="text-[10px]">
                        {sw.switch_type}
                      </Badge>
                      <span className="font-mono">{sw.bridge_name}</span>
                      <span>{t("storageNetwork.vds.mtuLabel", { mtu: sw.mtu })}</span>
                      <span>{t("storageNetwork.vds.hostsSyncedSummary", { synced: syncedHosts, total: totalHosts })}</span>
                    </div>
                  </button>
                );
              })}
            </CardContent>
          </Card>

          <div className="space-y-6 lg:col-span-8">
            {activeSwitch ? (
              <>
                <Card>
                  <CardHeader className="flex flex-row flex-wrap items-start justify-between gap-3">
                    <div>
                      <CardTitle className="flex flex-wrap items-center gap-2 text-base">
                        <span>{activeSwitch.name}</span>
                        <Badge variant="outline">v{activeSwitch.version}</Badge>
                        <Badge variant="secondary">{activeSwitch.switch_type}</Badge>
                      </CardTitle>
                      <CardDescription>
                        {renderTokens(t("storageNetwork.vds.bridgeLine"), {
                          bridge: <span className="font-mono">{activeSwitch.bridge_name}</span>,
                          uplink: activeSwitch.uplink_bond
                            ? t("storageNetwork.vds.uplinkSuffix", { uplink: activeSwitch.uplink_bond })
                            : "",
                          mtu: activeSwitch.mtu,
                          desc: activeSwitch.description ? ` · ${activeSwitch.description}` : "",
                        })}
                      </CardDescription>
                      <div className="mt-2 flex flex-wrap gap-1.5">
                        <Badge variant="outline" className="gap-1 text-xs">
                          <Shield className="size-3" aria-hidden="true" />
                          {t("storageNetwork.vds.promiscuousBadge", { state: policyState(activeSwitch.promiscuous_mode) })}
                        </Badge>
                        <Badge variant="outline" className="text-xs">
                          {t("storageNetwork.vds.forgedTransmitsBadge", {
                            state: policyState(activeSwitch.forged_transmits),
                          })}
                        </Badge>
                        <Badge variant="outline" className="text-xs">
                          {t("storageNetwork.vds.macChangesBadge", { state: policyState(activeSwitch.mac_changes) })}
                        </Badge>
                      </div>
                    </div>
                    {admin ? (
                      <div className="flex flex-wrap items-center gap-2">
                        <Button
                          type="button"
                          size="sm"
                          disabled={reconcile.isPending}
                          onClick={() =>
                            reconcile.mutate(activeSwitch.id, {
                              onSuccess: (res) =>
                                toast({
                                  title: t("storageNetwork.vds.reconciledTitle"),
                                  description: t("storageNetwork.vds.reconciledDesc", {
                                    synced: res.synced_count,
                                    failed: res.failed_count,
                                    version: res.switch_version,
                                  }),
                                }),
                            })
                          }
                        >
                          <RefreshCw className={`size-3.5 ${reconcile.isPending ? "animate-spin" : ""}`} aria-hidden="true" />
                          {t("storageNetwork.vds.reconcileHosts")}
                        </Button>
                        <Button type="button" size="sm" variant="outline" onClick={() => openEditSwitch(activeSwitch)}>
                          <Sliders className="size-3.5" aria-hidden="true" />
                          {t("storageNetwork.vds.settings")}
                        </Button>
                        <Button
                          type="button"
                          size="sm"
                          variant="ghost"
                          disabled={deleteSwitch.isPending}
                          onClick={() =>
                            deleteSwitch.mutate(activeSwitch.id, {
                              onSuccess: () =>
                                toast({ title: t("storageNetwork.vds.deletedTitle"), description: activeSwitch.name }),
                            })
                          }
                        >
                          <Trash2 className="size-3.5" aria-hidden="true" />
                        </Button>
                      </div>
                    ) : null}
                  </CardHeader>
                </Card>

                <Card>
                  <CardHeader className="flex flex-row items-center justify-between gap-2">
                    <div>
                      <CardTitle className="text-base">
                        {t("storageNetwork.vds.portGroupsTitle", { count: activeSwitch.portgroups?.length ?? 0 })}
                      </CardTitle>
                      <CardDescription>{t("storageNetwork.vds.portGroupsDesc")}</CardDescription>
                    </div>
                    {admin ? (
                      <Button type="button" size="sm" variant="outline" onClick={openCreatePg}>
                        <Plus className="size-3.5" aria-hidden="true" />
                        {t("storageNetwork.vds.addPortGroup")}
                      </Button>
                    ) : null}
                  </CardHeader>
                  <CardContent>
                    <Table>
                      <TableHeader>
                        <TableRow>
                          <TableHead>{t("storageNetwork.vds.colPortGroup")}</TableHead>
                          <TableHead>{t("storageNetwork.vds.colVlan")}</TableHead>
                          <TableHead>{t("storageNetwork.vds.colIngressQos")}</TableHead>
                          <TableHead>{t("storageNetwork.vds.colEgressQos")}</TableHead>
                          {admin ? <TableHead className="text-right">{t("common.actions")}</TableHead> : null}
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {(activeSwitch.portgroups ?? []).map((pg) => (
                          <TableRow key={pg.id}>
                            <TableCell className="font-medium">
                              <div className="flex items-center gap-1.5">
                                <span>{pg.name}</span>
                                {pg.is_default ? <Badge variant="default">{t("storageNetwork.vds.defaultBadge")}</Badge> : null}
                              </div>
                            </TableCell>
                            <TableCell className="text-xs">
                              {pg.vlan_mode === "access"
                                ? t("storageNetwork.vds.vlanAccessValue", { id: pg.vlan_id ?? "" })
                                : pg.vlan_mode === "trunk"
                                  ? t("storageNetwork.vds.vlanTrunkValue", {
                                      vlans: (pg.trunk_vlans ?? []).join(", "),
                                      native: pg.native_vlan_id
                                        ? t("storageNetwork.vds.nativeVlanSuffix", { id: pg.native_vlan_id })
                                        : "",
                                    })
                                  : t("storageNetwork.vds.vlanUntagged")}
                            </TableCell>
                            <TableCell className="text-xs tabular-nums">
                              {pg.ingress_avg_kbps != null
                                ? t("storageNetwork.vds.qosValue", {
                                    avg: pg.ingress_avg_kbps,
                                    peak: pg.ingress_peak_kbps ?? "—",
                                  })
                                : t("storageNetwork.vds.unlimited")}
                            </TableCell>
                            <TableCell className="text-xs tabular-nums">
                              {pg.egress_avg_kbps != null
                                ? t("storageNetwork.vds.qosValue", {
                                    avg: pg.egress_avg_kbps,
                                    peak: pg.egress_peak_kbps ?? "—",
                                  })
                                : t("storageNetwork.vds.unlimited")}
                            </TableCell>
                            {admin ? (
                              <TableCell className="text-right">
                                <div className="inline-flex gap-1">
                                  <Button
                                    type="button"
                                    size="icon"
                                    className="size-7"
                                    variant="ghost"
                                    onClick={() => openEditPg(pg)}
                                  >
                                    <Pencil className="size-3.5" aria-hidden="true" />
                                  </Button>
                                  <Button
                                    type="button"
                                    size="icon"
                                    className="size-7"
                                    variant="ghost"
                                    disabled={deletePg.isPending}
                                    onClick={() =>
                                      deletePg.mutate(
                                        { switchId: activeSwitch.id, portgroupId: pg.id },
                                        {
                                          onSuccess: () =>
                                            toast({ title: t("storageNetwork.vds.pgRemovedTitle"), description: pg.name }),
                                        }
                                      )
                                    }
                                  >
                                    <Trash2 className="size-3.5" aria-hidden="true" />
                                  </Button>
                                </div>
                              </TableCell>
                            ) : null}
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>
                  </CardContent>
                </Card>

                <Card>
                  <CardHeader>
                    <CardTitle className="text-base">{t("storageNetwork.vds.matrixTitle")}</CardTitle>
                    <CardDescription>
                      {t("storageNetwork.vds.matrixDesc", { version: activeSwitch.version })}
                    </CardDescription>
                  </CardHeader>
                  <CardContent>
                    {(activeSwitch.host_states ?? []).length === 0 ? (
                      <p className="text-sm text-muted-foreground">{t("storageNetwork.vds.noNodes")}</p>
                    ) : (
                      <Table>
                        <TableHeader>
                          <TableRow>
                            <TableHead>{t("storageNetwork.vds.colHost")}</TableHead>
                            <TableHead>{t("storageNetwork.vds.colNodeStatus")}</TableHead>
                            <TableHead>{t("storageNetwork.vds.colSyncStatus")}</TableHead>
                            <TableHead>{t("storageNetwork.vds.colVersion")}</TableHead>
                            <TableHead>{t("storageNetwork.vds.colDetails")}</TableHead>
                          </TableRow>
                        </TableHeader>
                        <TableBody>
                          {(activeSwitch.host_states ?? []).map((host) => (
                            <TableRow key={host.node_id}>
                              <TableCell className="font-medium">{host.node_name}</TableCell>
                              <TableCell>
                                <StatusBadge status={host.node_status} />
                              </TableCell>
                              <TableCell>
                                {host.in_sync ? (
                                  <Badge variant="secondary">{t("storageNetwork.vds.inSync")}</Badge>
                                ) : (
                                  <Badge variant="destructive">{host.status}</Badge>
                                )}
                              </TableCell>
                              <TableCell className="text-xs tabular-nums">
                                v{host.reconciled_version} / v{activeSwitch.version}
                              </TableCell>
                              <TableCell className="text-xs text-muted-foreground">
                                {host.last_error
                                  ? host.last_error
                                  : host.last_synced_at
                                    ? t("storageNetwork.vds.syncedAt", { time: formatAbsolute(host.last_synced_at) })
                                    : t("storageNetwork.vds.pendingPush")}
                              </TableCell>
                            </TableRow>
                          ))}
                        </TableBody>
                      </Table>
                    )}
                  </CardContent>
                </Card>
              </>
            ) : null}
          </div>
        </div>
      )}

      <Dialog open={switchOpen} onOpenChange={setSwitchOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {editingSwitch ? t("storageNetwork.vds.editSwitchTitle") : t("storageNetwork.vds.newSwitchTitle")}
            </DialogTitle>
            <DialogDescription>{t("storageNetwork.vds.switchDialogDesc")}</DialogDescription>
          </DialogHeader>
          <form className="space-y-3" onSubmit={handleSaveSwitch}>
            {!editingSwitch ? (
              <>
                <Field label={t("storageNetwork.vds.clusterLabel")} htmlFor="vds-cluster" required>
                  <ResourceSelect
                    value={swClusterId}
                    onValueChange={setSwClusterId}
                    id="vds-cluster"
                    placeholder={t("storageNetwork.vds.clusterPlaceholder")}
                    title={t("storageNetwork.vds.clusterLabel")}
                    options={clusters.map((cluster) => ({ value: cluster.id, label: cluster.name }))}
                  />
                </Field>
                <div className="grid gap-3 sm:grid-cols-2">
                  <Field label={t("storageNetwork.vds.switchNameLabel")} htmlFor="vds-name" required>
                    <Input
                      id="vds-name"
                      value={swName}
                      maxLength={64}
                      placeholder={t("storageNetwork.vds.switchNamePlaceholder")}
                      onChange={(e) => setSwName(e.target.value)}
                    />
                  </Field>
                  <Field label={t("storageNetwork.vds.datapathTypeLabel")} htmlFor="vds-type">
                    <Select value={swType} onValueChange={(v) => setSwType(v as VdsSwitchType)}>
                      <SelectTrigger id="vds-type">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        {switchTypes.map((item) => (
                          <SelectItem key={item.value} value={item.value}>
                            {item.label}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </Field>
                </div>
              </>
            ) : null}

            <div className="grid gap-3 sm:grid-cols-3">
              <Field label={t("storageNetwork.vds.hostBridgeLabel")} htmlFor="vds-bridge" required>
                <Input id="vds-bridge" value={swBridge} maxLength={15} onChange={(e) => setSwBridge(e.target.value)} />
              </Field>
              <Field label={t("storageNetwork.vds.uplinkBondLabel")} htmlFor="vds-uplink">
                <Input
                  id="vds-uplink"
                  value={swUplink}
                  maxLength={15}
                  placeholder={t("storageNetwork.vds.uplinkBondPlaceholder")}
                  onChange={(e) => setSwUplink(e.target.value)}
                />
              </Field>
              <Field label={t("storageNetwork.vds.mtuFieldLabel")} htmlFor="vds-mtu">
                <Input id="vds-mtu" type="number" min={576} max={9216} value={swMtu} onChange={(e) => setSwMtu(e.target.value)} />
              </Field>
            </div>

            <Field label={t("common.description")} htmlFor="vds-desc">
              <Input id="vds-desc" value={swDesc} maxLength={256} onChange={(e) => setSwDesc(e.target.value)} />
            </Field>

            <div className="space-y-2 rounded-lg border bg-muted/20 p-3">
              <CheckboxRow id="vds-promisc" checked={swPromisc} onCheckedChange={setSwPromisc} label={t("storageNetwork.vds.allowPromisc")} />
              <CheckboxRow id="vds-forged" checked={swForged} onCheckedChange={setSwForged} label={t("storageNetwork.vds.allowForged")} />
              <CheckboxRow id="vds-mac" checked={swMacChanges} onCheckedChange={setSwMacChanges} label={t("storageNetwork.vds.allowMacChanges")} />
            </div>

            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setSwitchOpen(false)}>
                {t("common.cancel")}
              </Button>
              <Button
                type="submit"
                disabled={(!editingSwitch && (!swName.trim() || !swBridge.trim())) || createSwitch.isPending || updateSwitch.isPending}
              >
                {editingSwitch ? t("common.saveChanges") : t("storageNetwork.vds.createAndPush")}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      <Dialog open={pgOpen} onOpenChange={setPgOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              {editingPg
                ? t("storageNetwork.vds.editPgTitle", { name: editingPg.name })
                : t("storageNetwork.vds.addPgTitle")}
            </DialogTitle>
            <DialogDescription>{t("storageNetwork.vds.pgDialogDesc")}</DialogDescription>
          </DialogHeader>
          <form className="space-y-3" onSubmit={handleSavePg}>
            {!editingPg ? (
              <Field label={t("storageNetwork.vds.pgNameLabel")} htmlFor="pg-name" required>
                <Input
                  id="pg-name"
                  value={pgName}
                  maxLength={64}
                  placeholder={t("storageNetwork.vds.pgNamePlaceholder")}
                  onChange={(e) => setPgName(e.target.value)}
                />
              </Field>
            ) : null}

            <CheckboxRow id="pg-def" checked={pgDefault} onCheckedChange={setPgDefault} label={t("storageNetwork.vds.pgDefaultLabel")} />

            <Field label={t("storageNetwork.vds.vlanModeLabel")} htmlFor="pg-vmode">
              <Select value={pgVlanMode} onValueChange={(v) => setPgVlanMode(v as VdsVlanMode)}>
                <SelectTrigger id="pg-vmode">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="none">{t("storageNetwork.vds.vlanModeNone")}</SelectItem>
                  <SelectItem value="access">{t("storageNetwork.vds.vlanModeAccess")}</SelectItem>
                  <SelectItem value="trunk">{t("storageNetwork.vds.vlanModeTrunk")}</SelectItem>
                </SelectContent>
              </Select>
            </Field>

            {pgVlanMode === "access" ? (
              <Field label={t("storageNetwork.vds.vlanIdLabel")} htmlFor="pg-vlan">
                <Input id="pg-vlan" type="number" min={1} max={4094} value={pgVlanId} onChange={(e) => setPgVlanId(e.target.value)} />
              </Field>
            ) : pgVlanMode === "trunk" ? (
              <div className="grid gap-3 sm:grid-cols-2">
                <Field label={t("storageNetwork.vds.trunkVlansLabel")} htmlFor="pg-trunks">
                  <Input id="pg-trunks" value={pgTrunkVlans} onChange={(e) => setPgTrunkVlans(e.target.value)} />
                </Field>
                <Field label={t("storageNetwork.vds.nativeVlanLabel")} htmlFor="pg-native">
                  <Input id="pg-native" type="number" min={1} max={4094} value={pgNativeVlan} onChange={(e) => setPgNativeVlan(e.target.value)} />
                </Field>
              </div>
            ) : null}

            <div className="grid gap-3 sm:grid-cols-3">
              <Field label={t("storageNetwork.vds.inAvgLabel")} htmlFor="pg-in-avg">
                <Input id="pg-in-avg" type="number" min={0} value={pgInAvg} placeholder={t("common.optional")} onChange={(e) => setPgInAvg(e.target.value)} />
              </Field>
              <Field label={t("storageNetwork.vds.inPeakLabel")} htmlFor="pg-in-peak">
                <Input id="pg-in-peak" type="number" min={0} value={pgInPeak} placeholder={t("common.optional")} onChange={(e) => setPgInPeak(e.target.value)} />
              </Field>
              <Field label={t("storageNetwork.vds.inBurstLabel")} htmlFor="pg-in-burst">
                <Input id="pg-in-burst" type="number" min={0} value={pgInBurst} placeholder={t("common.optional")} onChange={(e) => setPgInBurst(e.target.value)} />
              </Field>
            </div>

            <div className="grid gap-3 sm:grid-cols-3">
              <Field label={t("storageNetwork.vds.outAvgLabel")} htmlFor="pg-out-avg">
                <Input id="pg-out-avg" type="number" min={0} value={pgOutAvg} placeholder={t("common.optional")} onChange={(e) => setPgOutAvg(e.target.value)} />
              </Field>
              <Field label={t("storageNetwork.vds.outPeakLabel")} htmlFor="pg-out-peak">
                <Input id="pg-out-peak" type="number" min={0} value={pgOutPeak} placeholder={t("common.optional")} onChange={(e) => setPgOutPeak(e.target.value)} />
              </Field>
              <Field label={t("storageNetwork.vds.outBurstLabel")} htmlFor="pg-out-burst">
                <Input id="pg-out-burst" type="number" min={0} value={pgOutBurst} placeholder={t("common.optional")} onChange={(e) => setPgOutBurst(e.target.value)} />
              </Field>
            </div>

            <DialogFooter>
              <Button type="button" variant="outline" onClick={() => setPgOpen(false)}>
                {t("common.cancel")}
              </Button>
              <Button type="submit" disabled={(!editingPg && !pgName.trim()) || createPg.isPending || updatePg.isPending}>
                {editingPg ? t("storageNetwork.vds.savePgSubmit") : t("storageNetwork.vds.addPortGroup")}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  );
}
