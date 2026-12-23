"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import { Globe, Link2, Loader2, Network, Plus, Shield, Trash2 } from "lucide-react";
import type { SecurityRuleSpec } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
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
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useToast } from "@/hooks/use-toast";
import { useManagedVms } from "@/queries/compute";
import {
  useAllocateIp,
  useApplySecurityGroup,
  useBindFloatingIp,
  useCreateHostBond,
  useCreateSecurityGroup,
  useCreateVirtualNetwork,
  useDeleteHostBond,
  useDeleteSecurityGroup,
  useDeleteVirtualNetwork,
  useHostBonds,
  useIpAllocations,
  useReleaseIp,
  useSecurityGroups,
  useVirtualNetworks,
} from "@/queries/networking";
import { useNodes } from "@/queries/nodes";
import { EmptyState } from "../empty-state";
import { Field } from "../form-bits";
import { useI18n } from "../i18n-provider";
import { SectionHeader } from "../section-header";
import { StatusBadge } from "../status-badge";

type ForwardMode = "isolated" | "nat" | "bridge" | "route" | "open";
type BondMode = "balance-rr" | "active-backup" | "balance-xor" | "broadcast" | "802.3ad" | "balance-tlb" | "balance-alb";

export function NetworkingSection({ admin }: { admin: boolean }) {
  const { t } = useI18n();
  const { toast } = useToast();
  const networksQuery = useVirtualNetworks();
  const nodesQuery = useNodes(undefined, { enabled: admin });
  const createNet = useCreateVirtualNetwork();
  const deleteNet = useDeleteVirtualNetwork();

  const nodes = nodesQuery.data ?? [];
  const [createOpen, setCreateOpen] = React.useState(false);
  const [nodeId, setNodeId] = React.useState("");
  const selectedNodeId = nodeId || nodes[0]?.id || "";
  const [name, setName] = React.useState("");
  const [forwardMode, setForwardMode] = React.useState<ForwardMode>("nat");
  const [bridgeName, setBridgeName] = React.useState("");
  const [vlanId, setVlanId] = React.useState("");
  const [cidr, setCidr] = React.useState("10.20.0.0/24");
  const [dhcpStart, setDhcpStart] = React.useState("10.20.0.10");
  const [dhcpEnd, setDhcpEnd] = React.useState("10.20.0.200");

  const items = networksQuery.data ?? [];

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.networking")}
        title={t("nav.sections.networking")}
        description={t("sections.descriptions.networking")}
        actions={
          admin ? (
            <Button onClick={() => setCreateOpen(true)} className="gap-1.5">
              <Plus className="size-4" aria-hidden="true" />
              {t("storageNetwork.networks.defineNetwork")}
            </Button>
          ) : null
        }
      />

      <Card>
        <CardHeader className="border-b pb-4">
          <CardTitle>{t("storageNetwork.networks.cardTitle", { count: items.length })}</CardTitle>
        </CardHeader>
        <CardContent className="p-0">
          {items.length === 0 ? (
            <EmptyState
              icon={Network}
              title={t("storageNetwork.networks.emptyTitle")}
              description={t("storageNetwork.networks.emptyDescription")}
            />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">{t("common.name")}</TableHead>
                  <TableHead>{t("storageNetwork.networks.colModeBridgeVlan")}</TableHead>
                  <TableHead>{t("storageNetwork.networks.colCidrDhcp")}</TableHead>
                  <TableHead>{t("storageNetwork.networks.colState")}</TableHead>
                  {admin ? <TableHead className="pr-6 text-right">{t("common.actions")}</TableHead> : null}
                </TableRow>
              </TableHeader>
              <TableBody>
                {items.map((net) => (
                  <TableRow key={net.id}>
                    <TableCell className="pl-6 font-medium">{net.name}</TableCell>
                    <TableCell className="font-mono text-xs text-muted-foreground">
                      {net.forward_mode}
                      {net.bridge_name ? ` · ${net.bridge_name}` : ""}
                      {net.vlan_id != null ? ` · ${t("storageNetwork.networks.vlanTag", { id: net.vlan_id })}` : ""}
                    </TableCell>
                    <TableCell className="font-mono text-xs text-muted-foreground">
                      {net.cidr ?? t("storageNetwork.networks.layer2Only")}
                      {net.dhcp_start && net.dhcp_end ? ` (${net.dhcp_start}–${net.dhcp_end})` : ""}
                    </TableCell>
                    <TableCell>
                      <StatusBadge status={net.state} />
                    </TableCell>
                    {admin ? (
                      <TableCell className="pr-6 text-right">
                        <Button
                          variant="ghost"
                          size="sm"
                          disabled={deleteNet.isPending}
                          onClick={() =>
                            deleteNet.mutate(net.id, {
                              onSuccess: () =>
                                toast({ title: t("storageNetwork.networks.deletedToast"), description: net.name }),
                            })
                          }
                        >
                          <Trash2 className="size-4 text-destructive" aria-hidden="true" />
                        </Button>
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
          <DialogContent className="sm:max-w-xl">
            <DialogHeader>
              <DialogTitle>{t("storageNetwork.networks.dialogTitle")}</DialogTitle>
              <DialogDescription>{t("storageNetwork.networks.dialogDescription")}</DialogDescription>
            </DialogHeader>
            <form
              className="grid gap-4 sm:grid-cols-2"
              onSubmit={(e) => {
                e.preventDefault();
                createNet.mutate(
                  {
                    node_id: selectedNodeId,
                    name: name.trim(),
                    forward_mode: forwardMode,
                    bridge_name: bridgeName.trim() || null,
                    vlan_id: vlanId.trim() ? Number(vlanId) : null,
                    cidr: cidr.trim() || null,
                    dhcp_start: dhcpStart.trim() || null,
                    dhcp_end: dhcpEnd.trim() || null,
                    autostart: true,
                  },
                  {
                    onSuccess: (created) => {
                      toast({ title: t("storageNetwork.networks.createdToast"), description: created.name });
                      setName("");
                      setCreateOpen(false);
                    },
                    onError: (err) =>
                      toast({
                        variant: "destructive",
                        title: t("storageNetwork.networks.createErrorTitle"),
                        description:
                          err instanceof Error ? err.message : t("storageNetwork.networks.createErrorFallback"),
                      }),
                  }
                );
              }}
            >
              <Field label={t("storageNetwork.networks.targetHostLabel")} required>
                <ResourceSelect
                  value={selectedNodeId}
                  onValueChange={setNodeId}
                  placeholder={t("storageNetwork.networks.targetHostPlaceholder")}
                  title={t("storageNetwork.networks.targetHostLabel")}
                  options={nodes.map((node) => ({
                    value: node.id,
                    label: node.name,
                    filters: { [t("common.status")]: node.status, [t("nav.sections.clusters")]: node.cluster_name },
                    keywords: [node.hostname ?? ""],
                  }))}
                />
              </Field>
              <Field label={t("storageNetwork.networks.networkNameLabel")} htmlFor="vnet-name" required>
                <Input id="vnet-name" value={name} onChange={(e) => setName(e.target.value)} placeholder="tenant-vlan20" />
              </Field>
              <Field label={t("storageNetwork.networks.forwardModeLabel")}>
                <Select value={forwardMode} onValueChange={(v) => setForwardMode(v as ForwardMode)}>
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="nat">{t("storageNetwork.networks.modeNat")}</SelectItem>
                    <SelectItem value="isolated">{t("storageNetwork.networks.modeIsolated")}</SelectItem>
                    <SelectItem value="bridge">{t("storageNetwork.networks.modeBridge")}</SelectItem>
                    <SelectItem value="route">{t("storageNetwork.networks.modeRoute")}</SelectItem>
                    <SelectItem value="open">{t("storageNetwork.networks.modeOpen")}</SelectItem>
                  </SelectContent>
                </Select>
              </Field>
              <Field label={t("storageNetwork.networks.bridgeDeviceLabel")} htmlFor="vnet-bridge">
                <Input
                  id="vnet-bridge"
                  value={bridgeName}
                  onChange={(e) => setBridgeName(e.target.value)}
                  placeholder="br-tenant20"
                />
              </Field>
              <Field label={t("storageNetwork.networks.vlanIdLabel")} htmlFor="vnet-vlan">
                <Input
                  id="vnet-vlan"
                  type="number"
                  min={1}
                  max={4094}
                  value={vlanId}
                  onChange={(e) => setVlanId(e.target.value)}
                  placeholder={t("common.optional")}
                />
              </Field>
              <Field label={t("storageNetwork.networks.ipv4CidrLabel")} htmlFor="vnet-cidr">
                <Input id="vnet-cidr" value={cidr} onChange={(e) => setCidr(e.target.value)} placeholder="10.20.0.0/24" />
              </Field>
              <Field label={t("storageNetwork.networks.dhcpStartLabel")} htmlFor="vnet-dhcp-start">
                <Input id="vnet-dhcp-start" value={dhcpStart} onChange={(e) => setDhcpStart(e.target.value)} />
              </Field>
              <Field label={t("storageNetwork.networks.dhcpEndLabel")} htmlFor="vnet-dhcp-end">
                <Input id="vnet-dhcp-end" value={dhcpEnd} onChange={(e) => setDhcpEnd(e.target.value)} />
              </Field>
              <DialogFooter className="pt-2 sm:col-span-2">
                <Button type="button" variant="outline" onClick={() => setCreateOpen(false)}>
                  {t("common.cancel")}
                </Button>
                <Button type="submit" disabled={!selectedNodeId || !name.trim() || createNet.isPending} className="gap-1.5">
                  {createNet.isPending ? (
                    <Loader2 className="size-4 animate-spin" aria-hidden="true" />
                  ) : (
                    <Plus className="size-4" aria-hidden="true" />
                  )}
                  {t("storageNetwork.networks.createSubmit")}
                </Button>
              </DialogFooter>
            </form>
          </DialogContent>
        </Dialog>
      ) : null}
    </div>
  );
}

export function IpamSection({
  projectId,
  canOperate = true,
  currentUserId = null,
}: {
  projectId: string;
  canOperate?: boolean;
  currentUserId?: string | null;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const networksQuery = useVirtualNetworks();
  const allocationsQuery = useIpAllocations(projectId);
  const vmsQuery = useManagedVms(projectId);
  const allocateIp = useAllocateIp(projectId);
  const bindFloating = useBindFloatingIp(projectId);
  const releaseIp = useReleaseIp(projectId);

  const cidrNets = (networksQuery.data ?? []).filter((n) => Boolean(n.cidr));
  const [reserveOpen, setReserveOpen] = React.useState(false);
  const [netId, setNetId] = React.useState("");
  const selectedNetId = netId || cidrNets[0]?.id || "";
  const [requestedIp, setRequestedIp] = React.useState("");
  const [isFloating, setIsFloating] = React.useState(false);

  const vmById = new Map((vmsQuery.data ?? []).map((vm) => [vm.id, vm]));
  const allocations = allocationsQuery.data ?? [];

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.networking")}
        title={t("nav.sections.ipam")}
        description={t("sections.descriptions.ipam")}
        actions={
          canOperate ? (
            <Button onClick={() => setReserveOpen(true)} className="gap-1.5">
              <Plus className="size-4" aria-hidden="true" />
              {t("storageNetwork.ipam.reserveIp")}
            </Button>
          ) : null
        }
      />

      <Card>
        <CardHeader className="border-b pb-4">
          <CardTitle>{t("storageNetwork.ipam.cardTitle", { count: allocations.length })}</CardTitle>
        </CardHeader>
        <CardContent className="p-0">
          {allocations.length === 0 ? (
            <EmptyState
              icon={Globe}
              title={t("storageNetwork.ipam.emptyTitle")}
              description={t("storageNetwork.ipam.emptyDescription")}
            />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">{t("storageNetwork.ipam.colIpAddress")}</TableHead>
                  <TableHead>{t("storageNetwork.ipam.colType")}</TableHead>
                  <TableHead>{t("storageNetwork.ipam.colOwner")}</TableHead>
                  <TableHead>{t("storageNetwork.ipam.colAssignedVm")}</TableHead>
                  {canOperate ? <TableHead className="pr-6 text-right">{t("common.actions")}</TableHead> : null}
                </TableRow>
              </TableHeader>
              <TableBody>
                {allocations.map((item) => {
                  const targetVm = item.bound_vm_id ?? item.vm_id;
                  return (
                    <TableRow key={item.id}>
                      <TableCell className="pl-6 font-mono text-sm font-medium">{item.ip_address}</TableCell>
                      <TableCell>
                        <Badge variant={item.is_floating ? "default" : "secondary"}>
                          {item.is_floating ? t("storageNetwork.ipam.typeFloating") : t("storageNetwork.ipam.typeStatic")}
                        </Badge>
                      </TableCell>
                      <TableCell>
                        <div className="flex items-center gap-1.5 text-xs">
                          <span>
                            {item.owner_display_name ??
                              (item.owner_user_id ? item.owner_user_id.slice(0, 8) : t("storageNetwork.disks.ownerPlatform"))}
                          </span>
                          {currentUserId != null && item.owner_user_id === currentUserId ? (
                            <Badge variant="secondary" className="text-[10px]">
                              {t("storageNetwork.disks.badgeYou")}
                            </Badge>
                          ) : null}
                        </div>
                      </TableCell>
                      <TableCell>
                        {item.is_floating && canOperate ? (
                          <ResourceSelect
                            value={item.bound_vm_id ?? "unassigned"}
                            onValueChange={(val) =>
                              bindFloating.mutate(
                                { allocationId: item.id, vmId: val === "unassigned" ? null : val },
                                { onSuccess: () => toast({ title: t("storageNetwork.ipam.bindingUpdatedToast") }) }
                              )
                            }
                            className="h-8 w-48 text-xs"
                            options={[
                              { value: "unassigned", label: t("storageNetwork.ipam.unassigned") },
                              ...(vmsQuery.data ?? []).map((vm) => ({
                                value: vm.id,
                                label: vm.display_name,
                                filters: { [t("workloads.colNode")]: vm.node_name, [t("common.status")]: vm.observed_state ?? t("common.unknown") },
                                keywords: [vm.libvirt_uuid, vm.name],
                              })),
                            ]}
                          />
                        ) : (
                          <span className="text-xs text-muted-foreground">
                            {targetVm
                              ? vmById.get(targetVm)?.display_name ?? targetVm.slice(0, 8)
                              : item.is_floating
                                ? t("storageNetwork.ipam.unassigned")
                                : t("storageNetwork.ipam.reserved")}
                          </span>
                        )}
                      </TableCell>
                      {canOperate ? (
                        <TableCell className="pr-6 text-right">
                          <Button
                            variant="ghost"
                            size="sm"
                            disabled={releaseIp.isPending}
                            onClick={() =>
                              releaseIp.mutate(item.id, {
                                onSuccess: () => toast({ title: t("storageNetwork.ipam.releasedToast") }),
                              })
                            }
                          >
                            <Trash2 className="size-4 text-destructive" aria-hidden="true" />
                          </Button>
                        </TableCell>
                      ) : null}
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      <Dialog open={reserveOpen} onOpenChange={setReserveOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t("storageNetwork.ipam.dialogTitle")}</DialogTitle>
            <DialogDescription>{t("storageNetwork.ipam.dialogDescription")}</DialogDescription>
          </DialogHeader>
          <form
            className="space-y-4"
            onSubmit={(e) => {
              e.preventDefault();
              allocateIp.mutate(
                {
                  virtual_network_id: selectedNetId,
                  vm_id: null,
                  requested_ip: requestedIp.trim() || null,
                  is_floating: isFloating,
                },
                {
                  onSuccess: (created) => {
                    toast({ title: t("storageNetwork.ipam.reservedToast"), description: created.ip_address });
                    setRequestedIp("");
                    setReserveOpen(false);
                  },
                  onError: (err) =>
                    toast({
                      variant: "destructive",
                      title: t("storageNetwork.ipam.allocErrorTitle"),
                      description: err instanceof Error ? err.message : t("storageNetwork.ipam.allocErrorFallback"),
                    }),
                }
              );
            }}
          >
            <Field label={t("storageNetwork.ipam.cidrNetworkLabel")}>
              <ResourceSelect
                value={selectedNetId}
                onValueChange={setNetId}
                disabled={cidrNets.length === 0}
                placeholder={t("storageNetwork.ipam.cidrNetworkPlaceholder")}
                title={t("storageNetwork.ipam.cidrNetworkLabel")}
                options={cidrNets.map((net) => ({ value: net.id, label: `${net.name} (${net.cidr})` }))}
              />
            </Field>
            <Field label={t("storageNetwork.ipam.explicitIpLabel")} htmlFor="ipam-req-ip">
              <Input
                id="ipam-req-ip"
                value={requestedIp}
                onChange={(e) => setRequestedIp(e.target.value)}
                placeholder={t("storageNetwork.ipam.explicitIpPlaceholder")}
              />
            </Field>
            <label className="flex cursor-pointer items-center gap-2 text-xs font-medium">
              <Checkbox checked={isFloating} onCheckedChange={(c) => setIsFloating(Boolean(c))} />
              {t("storageNetwork.ipam.reserveFloatingLabel")}
            </label>
            <DialogFooter className="pt-2">
              <Button type="button" variant="outline" onClick={() => setReserveOpen(false)}>
                {t("common.cancel")}
              </Button>
              <Button type="submit" disabled={!selectedNetId || allocateIp.isPending} className="gap-1.5">
                {allocateIp.isPending ? (
                  <Loader2 className="size-4 animate-spin" aria-hidden="true" />
                ) : (
                  <Plus className="size-4" aria-hidden="true" />
                )}
                {t("storageNetwork.ipam.allocateSubmit")}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  );
}

export function SecurityGroupsSection({
  projectId,
  admin,
  canOperate = admin,
  currentUserId = null,
}: {
  projectId: string;
  admin: boolean;
  canOperate?: boolean;
  currentUserId?: string | null;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const groupsQuery = useSecurityGroups(projectId);
  const nodesQuery = useNodes(undefined, { enabled: admin });
  const createGroup = useCreateSecurityGroup(projectId);
  const deleteGroup = useDeleteSecurityGroup(projectId);
  const applyGroup = useApplySecurityGroup(projectId);

  const nodes = nodesQuery.data ?? [];
  const [createOpen, setCreateOpen] = React.useState(false);
  const [name, setName] = React.useState("");
  const [port, setPort] = React.useState("22");
  const [protocol, setProtocol] = React.useState<"tcp" | "udp" | "icmp" | "all">("tcp");
  const [cidr, setCidr] = React.useState("0.0.0.0/0");
  const [syncNodeByGroup, setSyncNodeByGroup] = React.useState<Record<string, string>>({});

  const groups = groupsQuery.data ?? [];

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.networking")}
        title={t("nav.sections.security-groups")}
        description={t("sections.descriptions.security-groups")}
        actions={
          canOperate ? (
            <Button onClick={() => setCreateOpen(true)} className="gap-1.5">
              <Plus className="size-4" aria-hidden="true" />
              {t("storageNetwork.securityGroups.createGroup")}
            </Button>
          ) : null
        }
      />

      <Card>
        <CardHeader className="border-b pb-4">
          <CardTitle>{t("storageNetwork.securityGroups.cardTitle", { count: groups.length })}</CardTitle>
        </CardHeader>
        <CardContent className="p-0">
          {groups.length === 0 ? (
            <EmptyState
              icon={Shield}
              title={t("storageNetwork.securityGroups.emptyTitle")}
              description={t("storageNetwork.securityGroups.emptyDescription")}
            />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">{t("common.name")}</TableHead>
                  <TableHead>{t("storageNetwork.securityGroups.colOwner")}</TableHead>
                  <TableHead>{t("storageNetwork.securityGroups.colRules")}</TableHead>
                  {admin ? <TableHead>{t("storageNetwork.securityGroups.colSyncToHost")}</TableHead> : null}
                  {canOperate ? <TableHead className="pr-6 text-right">{t("common.actions")}</TableHead> : null}
                </TableRow>
              </TableHeader>
              <TableBody>
                {groups.map((group) => {
                  const chosenNode = syncNodeByGroup[group.id] || nodes[0]?.id || "";
                  return (
                    <TableRow key={group.id}>
                      <TableCell className="pl-6 font-mono text-sm font-medium">{group.name}</TableCell>
                      <TableCell>
                        <div className="flex items-center gap-1.5 text-xs">
                          <span>
                            {group.owner_display_name ??
                              (group.owner_user_id ? group.owner_user_id.slice(0, 8) : t("storageNetwork.disks.ownerPlatform"))}
                          </span>
                          {currentUserId != null && group.owner_user_id === currentUserId ? (
                            <Badge variant="secondary" className="text-[10px]">
                              {t("storageNetwork.disks.badgeYou")}
                            </Badge>
                          ) : null}
                        </div>
                      </TableCell>
                      <TableCell className="text-xs text-muted-foreground">
                        {group.rules
                          .map(
                            (r) =>
                              `${r.direction} ${r.action} ${r.protocol}${
                                r.port_start != null ? `:${r.port_start}` : ""
                              }${r.cidr ? ` (${r.cidr})` : ""}`
                          )
                          .join("; ")}
                      </TableCell>
                      {admin ? (
                        <TableCell>
                          <div className="flex items-center gap-2">
                            <ResourceSelect
                              value={chosenNode}
                              onValueChange={(val) => setSyncNodeByGroup((prev) => ({ ...prev, [group.id]: val }))}
                              className="h-8 w-36 text-xs"
                              placeholder={t("storageNetwork.securityGroups.hostPlaceholder")}
                              options={nodes.map((n) => ({
                                value: n.id,
                                label: n.name,
                                filters: { [t("common.status")]: n.status, [t("nav.sections.clusters")]: n.cluster_name },
                                keywords: [n.hostname ?? ""],
                              }))}
                            />
                            <Button
                              size="sm"
                              variant="outline"
                              disabled={!chosenNode || applyGroup.isPending}
                              onClick={() =>
                                applyGroup.mutate(
                                  { groupId: group.id, nodeId: chosenNode },
                                  {
                                    onSuccess: () =>
                                      toast({
                                        title: t("storageNetwork.securityGroups.syncedToast"),
                                        description: group.name,
                                      }),
                                    onError: (err) =>
                                      toast({
                                        variant: "destructive",
                                        title: t("storageNetwork.securityGroups.syncErrorTitle"),
                                        description:
                                          err instanceof Error
                                            ? err.message
                                            : t("storageNetwork.securityGroups.syncErrorFallback"),
                                      }),
                                  }
                                )
                              }
                            >
                              {t("storageNetwork.securityGroups.apply")}
                            </Button>
                          </div>
                        </TableCell>
                      ) : null}
                      {canOperate ? (
                        <TableCell className="pr-6 text-right">
                          <Button
                            variant="ghost"
                            size="sm"
                            disabled={deleteGroup.isPending}
                            onClick={() =>
                              deleteGroup.mutate(group.id, {
                                onSuccess: () =>
                                  toast({
                                    title: t("storageNetwork.securityGroups.deletedToast"),
                                    description: group.name,
                                  }),
                              })
                            }
                          >
                            <Trash2 className="size-4 text-destructive" aria-hidden="true" />
                          </Button>
                        </TableCell>
                      ) : null}
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      <Dialog open={createOpen} onOpenChange={setCreateOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t("storageNetwork.securityGroups.dialogTitle")}</DialogTitle>
            <DialogDescription>{t("storageNetwork.securityGroups.dialogDescription")}</DialogDescription>
          </DialogHeader>
          <form
            className="space-y-4"
            onSubmit={(e) => {
              e.preventDefault();
              const portNum = (protocol === "tcp" || protocol === "udp") && port.trim() ? Number(port) : null;
              const rule: SecurityRuleSpec = {
                direction: "in",
                action: "accept",
                protocol,
                port_start: portNum,
                port_end: portNum,
                cidr: cidr.trim() || null,
                priority: 500,
              };
              createGroup.mutate(
                { name: name.trim(), description: null, rules: [rule] },
                {
                  onSuccess: (created) => {
                    toast({ title: t("storageNetwork.securityGroups.createdToast"), description: created.name });
                    setName("");
                    setCreateOpen(false);
                  },
                  onError: (err) =>
                    toast({
                      variant: "destructive",
                      title: t("storageNetwork.securityGroups.createErrorTitle"),
                      description:
                        err instanceof Error
                          ? err.message
                          : t("storageNetwork.securityGroups.createErrorFallback"),
                    }),
                }
              );
            }}
          >
            <Field label={t("storageNetwork.securityGroups.groupNameLabel")} htmlFor="sg-name" required>
              <Input id="sg-name" value={name} onChange={(e) => setName(e.target.value)} placeholder="web-ingress" />
            </Field>
            <div className="grid gap-3 sm:grid-cols-3">
              <Field label={t("storageNetwork.securityGroups.protocolLabel")}>
                <Select value={protocol} onValueChange={(v) => setProtocol(v as "tcp" | "udp" | "icmp" | "all")}>
                  <SelectTrigger>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="tcp">TCP</SelectItem>
                    <SelectItem value="udp">UDP</SelectItem>
                    <SelectItem value="icmp">ICMP</SelectItem>
                    <SelectItem value="all">{t("storageNetwork.securityGroups.protocolAll")}</SelectItem>
                  </SelectContent>
                </Select>
              </Field>
              <Field label={t("storageNetwork.securityGroups.portLabel")} htmlFor="sg-port">
                <Input
                  id="sg-port"
                  type="number"
                  disabled={protocol !== "tcp" && protocol !== "udp"}
                  value={port}
                  onChange={(e) => setPort(e.target.value)}
                />
              </Field>
              <Field label={t("storageNetwork.securityGroups.sourceCidrLabel")} htmlFor="sg-cidr">
                <Input id="sg-cidr" value={cidr} onChange={(e) => setCidr(e.target.value)} />
              </Field>
            </div>
            <DialogFooter className="pt-2">
              <Button type="button" variant="outline" onClick={() => setCreateOpen(false)}>
                {t("common.cancel")}
              </Button>
              <Button type="submit" disabled={!name.trim() || createGroup.isPending} className="gap-1.5">
                {createGroup.isPending ? (
                  <Loader2 className="size-4 animate-spin" aria-hidden="true" />
                ) : (
                  <Plus className="size-4" aria-hidden="true" />
                )}
                {t("storageNetwork.securityGroups.createSubmit")}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </div>
  );
}

export function HostBondsSection({ admin }: { admin: boolean }) {
  const { t } = useI18n();
  const { toast } = useToast();
  const bondsQuery = useHostBonds();
  const nodesQuery = useNodes(undefined, { enabled: admin });
  const createBond = useCreateHostBond();
  const deleteBond = useDeleteHostBond();

  const nodes = nodesQuery.data ?? [];
  const [createOpen, setCreateOpen] = React.useState(false);
  const [nodeId, setNodeId] = React.useState("");
  const selectedNodeId = nodeId || nodes[0]?.id || "";
  const [name, setName] = React.useState("bond0");
  const [mode, setMode] = React.useState<BondMode>("802.3ad");
  const [membersText, setMembersText] = React.useState("eth0, eth1");
  const [mtu, setMtu] = React.useState("");
  const [ipv4Cidr, setIpv4Cidr] = React.useState("");

  const bonds = bondsQuery.data ?? [];

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.networking")}
        title={t("nav.sections.bonds")}
        description={t("sections.descriptions.bonds")}
        actions={
          admin ? (
            <Button onClick={() => setCreateOpen(true)} className="gap-1.5">
              <Plus className="size-4" aria-hidden="true" />
              {t("storageNetwork.bonds.defineBond")}
            </Button>
          ) : null
        }
      />

      <Card>
        <CardHeader className="border-b pb-4">
          <CardTitle>{t("storageNetwork.bonds.cardTitle", { count: bonds.length })}</CardTitle>
        </CardHeader>
        <CardContent className="p-0">
          {bonds.length === 0 ? (
            <EmptyState
              icon={Link2}
              title={t("storageNetwork.bonds.emptyTitle")}
              description={t("storageNetwork.bonds.emptyDescription")}
            />
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">{t("storageNetwork.bonds.colBond")}</TableHead>
                  <TableHead>{t("storageNetwork.bonds.colMode")}</TableHead>
                  <TableHead>{t("storageNetwork.bonds.colMembers")}</TableHead>
                  <TableHead>{t("storageNetwork.bonds.colIpv4Mtu")}</TableHead>
                  <TableHead>{t("storageNetwork.bonds.colState")}</TableHead>
                  {admin ? <TableHead className="pr-6 text-right">{t("common.actions")}</TableHead> : null}
                </TableRow>
              </TableHeader>
              <TableBody>
                {bonds.map((bond) => (
                  <TableRow key={bond.id}>
                    <TableCell className="pl-6 font-medium">{bond.name}</TableCell>
                    <TableCell className="font-mono text-xs">{bond.mode}</TableCell>
                    <TableCell className="font-mono text-xs text-muted-foreground">{bond.members.join(", ")}</TableCell>
                    <TableCell className="font-mono text-xs text-muted-foreground">
                      {bond.ipv4_cidr ?? t("storageNetwork.bonds.l2Only")}
                      {bond.mtu != null ? t("storageNetwork.bonds.mtuSuffix", { mtu: bond.mtu }) : ""}
                    </TableCell>
                    <TableCell>
                      <StatusBadge status={bond.state} />
                    </TableCell>
                    {admin ? (
                      <TableCell className="pr-6 text-right">
                        <Button
                          variant="ghost"
                          size="sm"
                          disabled={deleteBond.isPending}
                          onClick={() =>
                            deleteBond.mutate(bond.id, {
                              onSuccess: () =>
                                toast({ title: t("storageNetwork.bonds.deletedToast"), description: bond.name }),
                            })
                          }
                        >
                          <Trash2 className="size-4 text-destructive" aria-hidden="true" />
                        </Button>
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
          <DialogContent className="sm:max-w-xl">
            <DialogHeader>
              <DialogTitle>{t("storageNetwork.bonds.dialogTitle")}</DialogTitle>
              <DialogDescription>{t("storageNetwork.bonds.dialogDescription")}</DialogDescription>
            </DialogHeader>
            <form
              className="grid gap-4 sm:grid-cols-2"
              onSubmit={(e) => {
                e.preventDefault();
                const members = membersText
                  .split(",")
                  .map((s) => s.trim())
                  .filter(Boolean);
                if (!selectedNodeId || !name.trim() || members.length < 2) return;
                createBond.mutate(
                  {
                    node_id: selectedNodeId,
                    name: name.trim(),
                    mode,
                    members,
                    mtu: mtu ? Number(mtu) : null,
                    miimon_ms: 100,
                    ipv4_cidr: ipv4Cidr.trim() || null,
                  },
                  {
                    onSuccess: (created) => {
                      toast({ title: t("storageNetwork.bonds.createdToast"), description: created.name });
                      setCreateOpen(false);
                    },
                    onError: (err) =>
                      toast({
                        variant: "destructive",
                        title: t("storageNetwork.bonds.createErrorTitle"),
                        description: err.message,
                      }),
                  }
                );
              }}
            >
              <Field label={t("storageNetwork.networks.targetHostLabel")} htmlFor="bond-node">
                <ResourceSelect
                  value={selectedNodeId}
                  onValueChange={setNodeId}
                  id="bond-node"
                  placeholder={t("storageNetwork.networks.targetHostPlaceholder")}
                  title={t("storageNetwork.networks.targetHostLabel")}
                  options={nodes.map((n) => ({
                    value: n.id,
                    label: n.name,
                    filters: { [t("common.status")]: n.status, [t("nav.sections.clusters")]: n.cluster_name },
                    keywords: [n.hostname ?? ""],
                  }))}
                />
              </Field>
              <Field label={t("storageNetwork.bonds.interfaceNameLabel")} htmlFor="bond-name">
                <Input id="bond-name" value={name} onChange={(e) => setName(e.target.value)} placeholder="bond0" />
              </Field>
              <Field label={t("storageNetwork.bonds.aggregationModeLabel")} htmlFor="bond-mode">
                <Select value={mode} onValueChange={(v) => setMode(v as BondMode)}>
                  <SelectTrigger id="bond-mode">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="802.3ad">{t("storageNetwork.bonds.modeLacp")}</SelectItem>
                    <SelectItem value="active-backup">active-backup</SelectItem>
                    <SelectItem value="balance-xor">balance-xor</SelectItem>
                    <SelectItem value="balance-rr">balance-rr</SelectItem>
                    <SelectItem value="balance-tlb">balance-tlb</SelectItem>
                    <SelectItem value="balance-alb">balance-alb</SelectItem>
                  </SelectContent>
                </Select>
              </Field>
              <Field label={t("storageNetwork.bonds.memberNicsLabel")} htmlFor="bond-members">
                <Input id="bond-members" value={membersText} onChange={(e) => setMembersText(e.target.value)} />
              </Field>
              <Field label={t("storageNetwork.bonds.mtuOptionalLabel")} htmlFor="bond-mtu">
                <Input id="bond-mtu" type="number" min={576} max={9000} value={mtu} onChange={(e) => setMtu(e.target.value)} placeholder="9000" />
              </Field>
              <Field label={t("storageNetwork.bonds.ipv4CidrOptionalLabel")} htmlFor="bond-cidr">
                <Input id="bond-cidr" value={ipv4Cidr} onChange={(e) => setIpv4Cidr(e.target.value)} placeholder="10.90.0.10/24" />
              </Field>
              <DialogFooter className="pt-2 sm:col-span-2">
                <Button type="button" variant="outline" onClick={() => setCreateOpen(false)}>
                  {t("common.cancel")}
                </Button>
                <Button type="submit" disabled={!selectedNodeId || !name.trim() || createBond.isPending} className="gap-1.5">
                  {createBond.isPending ? <Loader2 className="size-4 animate-spin" /> : <Plus className="size-4" />}
                  {t("storageNetwork.bonds.createSubmit")}
                </Button>
              </DialogFooter>
            </form>
          </DialogContent>
        </Dialog>
      ) : null}
    </div>
  );
}
