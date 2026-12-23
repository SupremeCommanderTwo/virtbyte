"use client";

import * as React from "react";
import { Boxes, KeyRound, Loader2, Plus, Server, ShieldOff } from "lucide-react";
import type { InvitationCreated } from "@/api/types";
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
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useToast } from "@/hooks/use-toast";
import { cn } from "@/lib/utils";
import { useCluster, useCreateCluster, useInfiniteClusters } from "@/queries/clusters";
import {
  useCreateInvitation,
  useInfiniteInvitations,
  useInvitation,
  useRevokeInvitation,
  type NodeKind,
} from "@/queries/enrollment";
import { useNodes } from "@/queries/nodes";
import { CopyButton } from "../copy-button";
import { QueryErrorState } from "@/components/virtbyte/query-error-state";
import { EmptyState } from "../empty-state";
import { Field, ReviewGroup, ReviewRow, SegmentedControl } from "../form-bits";
import { useI18n } from "../i18n-provider";
import { SectionHeader } from "../section-header";
import { StatusBadge } from "../status-badge";
import type { SectionId } from "../types";

export function ClustersSection({ onNavigate }: { onNavigate: (section: SectionId) => void }) {
  const { t, formatAbsolute, formatAge } = useI18n();
  const { toast } = useToast();
  const clustersQuery = useInfiniteClusters();
  const clusters = React.useMemo(
    () => clustersQuery.data?.pages.flatMap((page) => page.items) ?? [],
    [clustersQuery.data]
  );

  const [selectedClusterId, setSelectedClusterId] = React.useState("");
  const [selectedInvitationId, setSelectedInvitationId] = React.useState<string | null>(null);
  const [createClusterOpen, setCreateClusterOpen] = React.useState(false);
  const [inviteOpen, setInviteOpen] = React.useState(false);
  const [createdInvitation, setCreatedInvitation] = React.useState<InvitationCreated | null>(null);

  const activeClusterId = selectedClusterId || clusters[0]?.id || "";
  const activeClusterQuery = useCluster(activeClusterId);
  const clusterNodesQuery = useNodes(activeClusterId || undefined, { enabled: Boolean(activeClusterId) });
  const activeCluster = activeClusterQuery.data ?? clusters.find((c) => c.id === activeClusterId) ?? null;
  const clusterNodes = clusterNodesQuery.data ?? [];

  const invitationsQuery = useInfiniteInvitations(activeClusterId);
  const revokeInvitation = useRevokeInvitation(activeClusterId);
  const invitations = React.useMemo(
    () => invitationsQuery.data?.pages.flatMap((page) => page.items) ?? [],
    [invitationsQuery.data]
  );

  const handleRevoke = (enrollmentId: string, name: string) => {
    revokeInvitation.mutate(enrollmentId, {
      onSuccess: () =>
        toast({
          title: t("platformIdentity.clusters.toastRevokedTitle"),
          description: t("platformIdentity.clusters.toastRevokedDesc", { name }),
        }),
      onError: (error) =>
        toast({
          variant: "destructive",
          title: t("platformIdentity.clusters.toastRevokeErrorTitle"),
          description: error instanceof Error ? error.message : t("platformIdentity.clusters.toastRevokeErrorDesc"),
        }),
    });
  };

  return (
    <div className="space-y-5">
      <SectionHeader
        eyebrow={t("sections.eyebrows.platform")}
        title={t("nav.sections.clusters")}
        description={t("sections.descriptions.clusters")}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="outline" onClick={() => onNavigate("nodes")} className="gap-1.5">
              <Server className="size-4" aria-hidden="true" />
              {t("platformIdentity.clusters.viewNodes")}
            </Button>
            <Button onClick={() => setCreateClusterOpen(true)} className="gap-1.5">
              <Plus className="size-4" aria-hidden="true" />
              {t("platformIdentity.clusters.newCluster")}
            </Button>
          </div>
        }
      />

      {createdInvitation ? (
        <Alert>
          <KeyRound className="size-4" aria-hidden="true" />
          <AlertTitle className="flex items-center justify-between gap-2">
            <span>
              {t("platformIdentity.clusters.credentialsTitle", { name: createdInvitation.enrollment.name })}
            </span>
            <Button variant="ghost" size="sm" onClick={() => setCreatedInvitation(null)}>
              {t("platformIdentity.clusters.dismiss")}
            </Button>
          </AlertTitle>
          <AlertDescription className="mt-3 space-y-3">
            <div className="space-y-1">
              <p className="text-xs font-medium text-foreground">{t("platformIdentity.clusters.joinCommand")}</p>
              <div className="flex items-center justify-between gap-2 rounded-lg border bg-muted/50 px-3 py-2 font-mono text-xs">
                <span className="truncate">{createdInvitation.command}</span>
                <CopyButton
                  value={createdInvitation.command}
                  label={t("platformIdentity.clusters.copyJoinCommand")}
                />
              </div>
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-1">
                <p className="text-xs font-medium text-foreground">{t("platformIdentity.clusters.oneTimeToken")}</p>
                <div className="flex items-center justify-between gap-2 rounded-lg border bg-muted/50 px-3 py-1.5 font-mono text-xs">
                  <span className="truncate">{createdInvitation.token}</span>
                  <CopyButton
                    value={createdInvitation.token}
                    label={t("platformIdentity.clusters.copyEnrollmentToken")}
                  />
                </div>
              </div>
              <div className="space-y-1">
                <p className="text-xs font-medium text-foreground">{t("platformIdentity.clusters.serverPin")}</p>
                <div className="flex items-center justify-between gap-2 rounded-lg border bg-muted/50 px-3 py-1.5 font-mono text-xs">
                  <span className="truncate">{createdInvitation.server_pin}</span>
                  <CopyButton
                    value={createdInvitation.server_pin}
                    label={t("platformIdentity.clusters.copyServerPin")}
                  />
                </div>
              </div>
            </div>
          </AlertDescription>
        </Alert>
      ) : null}

      <div className="grid gap-6 lg:grid-cols-5">
        <Card className="lg:col-span-2">
          <CardHeader className="border-b pb-4">
            <CardTitle>{t("platformIdentity.clusters.cardTitle")}</CardTitle>
            <CardDescription>{t("platformIdentity.clusters.cardDesc")}</CardDescription>
          </CardHeader>
          <CardContent className="p-3">
            {clustersQuery.isError && <QueryErrorState query={clustersQuery} />}
            {clustersQuery.isError && clustersQuery.data === undefined ? null : clustersQuery.isLoading ? (
              <div className="flex items-center justify-center gap-2 py-8 text-sm text-muted-foreground">
                <Loader2 className="size-4 animate-spin" aria-hidden="true" />
                {t("platformIdentity.clusters.loadingClusters")}
              </div>
            ) : clusters.length === 0 ? (
              <EmptyState
                icon={Boxes}
                title={t("platformIdentity.clusters.emptyClustersTitle")}
                description={t("platformIdentity.clusters.emptyClustersDesc")}
                action={
                  <Button size="sm" onClick={() => setCreateClusterOpen(true)}>
                    {t("platformIdentity.clusters.createCluster")}
                  </Button>
                }
              />
            ) : (
              <div className="space-y-1.5">
                {clusters.map((cluster) => {
                  const selected = cluster.id === activeClusterId;
                  return (
                    <button
                      key={cluster.id}
                      type="button"
                      onClick={() => {
                        setSelectedClusterId(cluster.id);
                        setCreatedInvitation(null);
                      }}
                      className={cn(
                        "flex w-full cursor-pointer items-center justify-between rounded-lg border px-3.5 py-3 text-left transition-colors",
                        selected ? "border-primary bg-primary/5" : "border-border hover:bg-muted/50"
                      )}
                    >
                      <div className="min-w-0">
                        <p className="truncate font-medium text-foreground">{cluster.name}</p>
                        <p className="font-mono text-[11px] text-muted-foreground">{cluster.id.slice(0, 8)}</p>
                      </div>
                      <Badge variant={selected ? "default" : "secondary"} className="tabular-nums">
                        {t("platformIdentity.clusters.reportingBadge", {
                          reporting: cluster.reporting_count,
                          total: cluster.node_count,
                        })}
                      </Badge>
                    </button>
                  );
                })}
                {clustersQuery.hasNextPage ? (
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => clustersQuery.fetchNextPage()}
                    disabled={clustersQuery.isFetchingNextPage}
                    className="mt-2 w-full"
                  >
                    {clustersQuery.isFetchingNextPage
                      ? t("platformIdentity.clusters.loadingMore")
                      : t("platformIdentity.clusters.loadMoreClusters")}
                  </Button>
                ) : null}
              </div>
            )}
          </CardContent>
        </Card>

        <div className="space-y-6 lg:col-span-3">
          {activeCluster ? (
            <Card>
              <CardHeader className="flex flex-row items-center justify-between gap-4 border-b pb-4">
                <div>
                  <CardTitle className="flex items-center gap-2">
                    <span>{activeCluster.name}</span>
                    <CopyButton
                      value={activeCluster.id}
                      label={t("platformIdentity.clusters.copyClusterUuid", { id: activeCluster.id })}
                    />
                  </CardTitle>
                  <CardDescription>
                    {t("platformIdentity.clusters.reportingDetail", {
                      reporting: activeCluster.reporting_count,
                      total: activeCluster.node_count,
                    })}
                  </CardDescription>
                </div>
                <Button variant="ghost" size="sm" onClick={() => onNavigate("nodes")}>
                  {t("platformIdentity.clusters.manageHosts")}
                </Button>
              </CardHeader>
              <CardContent className="p-0">
                {clusterNodes.length === 0 ? (
                  <p className="px-6 py-4 text-xs text-muted-foreground">{t("platformIdentity.clusters.noNodes")}</p>
                ) : (
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead className="pl-6">{t("platformIdentity.clusters.colNode")}</TableHead>
                        <TableHead>{t("common.status")}</TableHead>
                        <TableHead className="pr-6 text-right">{t("platformIdentity.clusters.colLastSeen")}</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {clusterNodes.map((node) => (
                        <TableRow key={node.id}>
                          <TableCell className="pl-6 font-medium text-foreground">{node.name}</TableCell>
                          <TableCell>
                            <div className="flex items-center gap-1.5">
                              <StatusBadge status={node.status} />
                              {node.maintenance ? <StatusBadge status="maintenance" /> : null}
                            </div>
                          </TableCell>
                          <TableCell className="pr-6 text-right text-xs text-muted-foreground">
                            {formatAge(node.last_seen_at_unix_ms)}
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                )}
              </CardContent>
            </Card>
          ) : null}

          <Card>
            <CardHeader className="flex flex-row items-center justify-between gap-4 border-b pb-4">
              <div>
                <CardTitle>
                  {activeCluster
                    ? t("platformIdentity.clusters.invitationsFor", { name: activeCluster.name })
                    : t("platformIdentity.clusters.invitationsTitle")}
                </CardTitle>
                <CardDescription>{t("platformIdentity.clusters.invitationsDesc")}</CardDescription>
              </div>
              {activeCluster ? (
                <Button size="sm" onClick={() => setInviteOpen(true)} className="gap-1.5">
                  <Plus className="size-4" aria-hidden="true" />
                  {t("platformIdentity.clusters.inviteNode")}
                </Button>
              ) : null}
            </CardHeader>
            <CardContent className="p-0">
              {!activeCluster ? (
                <EmptyState
                  icon={KeyRound}
                  title={t("platformIdentity.clusters.selectClusterTitle")}
                  description={t("platformIdentity.clusters.selectClusterDesc")}
                />
              ) : invitations.length === 0 ? (
                <EmptyState
                  icon={KeyRound}
                  title={t("platformIdentity.clusters.noInvitationsTitle")}
                  description={t("platformIdentity.clusters.noInvitationsDesc", { name: activeCluster.name })}
                  action={
                    <Button size="sm" onClick={() => setInviteOpen(true)} className="gap-1.5">
                      <Plus className="size-4" aria-hidden="true" />
                      {t("platformIdentity.clusters.inviteNode")}
                    </Button>
                  }
                />
              ) : (
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead className="pl-6">{t("platformIdentity.clusters.colNode")}</TableHead>
                      <TableHead>{t("platformIdentity.clusters.colKindUrl")}</TableHead>
                      <TableHead>{t("common.status")}</TableHead>
                      <TableHead>{t("platformIdentity.clusters.colExpires")}</TableHead>
                      <TableHead className="pr-6 text-right">{t("platformIdentity.clusters.colAction")}</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {invitations.map((inv) => {
                      const revocable = inv.status.toLowerCase() === "pending";
                      return (
                        <TableRow key={inv.id}>
                          <TableCell className="pl-6">
                            <button
                              type="button"
                              onClick={() => setSelectedInvitationId(inv.id)}
                              className="cursor-pointer font-medium text-foreground hover:text-primary hover:underline underline-offset-4"
                            >
                              {inv.name}
                            </button>
                          </TableCell>
                          <TableCell>
                            <div className="space-y-0.5">
                              <Badge variant="outline" className="text-[11px] capitalize">
                                {inv.kind}
                              </Badge>
                              {inv.agent_url ? (
                                <p className="font-mono text-[11px] text-muted-foreground">{inv.agent_url}</p>
                              ) : null}
                            </div>
                          </TableCell>
                          <TableCell>
                            <StatusBadge status={inv.status} />
                          </TableCell>
                          <TableCell
                            className="text-xs text-muted-foreground"
                            title={formatAbsolute(inv.expires_at_unix_ms)}
                          >
                            {formatAge(inv.expires_at_unix_ms)}
                          </TableCell>
                          <TableCell className="pr-6 text-right">
                            {revocable ? (
                              <Button
                                variant="ghost"
                                size="sm"
                                disabled={revokeInvitation.isPending}
                                onClick={() => handleRevoke(inv.id, inv.name)}
                                className="gap-1 text-destructive hover:text-destructive"
                              >
                                  <ShieldOff className="size-3.5" aria-hidden="true" />
                                  {t("platformIdentity.clusters.revoke")}
                                </Button>
                              ) : (
                                <Button
                                  variant="ghost"
                                  size="sm"
                                  onClick={() => setSelectedInvitationId(inv.id)}
                                >
                                  {t("platformIdentity.clusters.details")}
                                </Button>
                              )}
                            </TableCell>
                          </TableRow>
                        );
                      })}
                    </TableBody>
                  </Table>
                )}
                {invitationsQuery.hasNextPage ? (
                  <div className="flex justify-center border-t py-4">
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => invitationsQuery.fetchNextPage()}
                      disabled={invitationsQuery.isFetchingNextPage}
                    >
                      {invitationsQuery.isFetchingNextPage
                        ? t("platformIdentity.clusters.loadingMore")
                        : t("platformIdentity.clusters.loadMoreInvitations")}
                    </Button>
                  </div>
                ) : null}
            </CardContent>
          </Card>
        </div>
      </div>

      <CreateClusterDialog open={createClusterOpen} onOpenChange={setCreateClusterOpen} />

      {activeCluster ? (
        <>
          <InviteNodeDialog
            clusterId={activeCluster.id}
            clusterName={activeCluster.name}
            open={inviteOpen}
            onOpenChange={setInviteOpen}
            onCreated={setCreatedInvitation}
          />
          <InvitationDetailDialog
            key={selectedInvitationId ?? "closed"}
            clusterId={activeCluster.id}
            enrollmentId={selectedInvitationId}
            onRevoke={(id, name) => {
              handleRevoke(id, name);
              setSelectedInvitationId(null);
            }}
            onClose={() => setSelectedInvitationId(null)}
          />
        </>
      ) : null}
    </div>
  );
}

function InvitationDetailDialog({
  clusterId,
  enrollmentId,
  onRevoke,
  onClose,
}: {
  clusterId: string;
  enrollmentId: string | null;
  onRevoke: (enrollmentId: string, name: string) => void;
  onClose: () => void;
}) {
  const { t, formatAbsolute } = useI18n();
  const query = useInvitation(clusterId, enrollmentId ?? "");
  const inv = query.data;

  return (
    <Dialog open={Boolean(enrollmentId)} onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>
            {inv
              ? t("platformIdentity.clusters.invitationDialogTitle", { name: inv.name })
              : t("platformIdentity.clusters.invitationDialogFallback")}
          </DialogTitle>
          <DialogDescription className="font-mono text-xs">{enrollmentId ?? ""}</DialogDescription>
        </DialogHeader>
        {query.isLoading || !inv ? (
          <div className="flex items-center justify-center gap-2 py-8 text-sm text-muted-foreground">
            <Loader2 className="size-4 animate-spin" aria-hidden="true" />
            {t("platformIdentity.clusters.loadingInvitation")}
          </div>
        ) : (
          <div className="space-y-4">
            <ReviewGroup title={t("platformIdentity.clusters.enrollmentRecord")}>
              <ReviewRow
                label={t("platformIdentity.clusters.enrollmentId")}
                value={
                  <span className="inline-flex items-center gap-1 font-mono text-xs">
                    {inv.id}
                    <CopyButton value={inv.id} label={t("platformIdentity.clusters.copyEnrollmentUuid")} />
                  </span>
                }
              />
              <ReviewRow
                label={t("platformIdentity.clusters.nodeId")}
                value={
                  <span className="inline-flex items-center gap-1 font-mono text-xs">
                    {inv.node_id}
                    <CopyButton value={inv.node_id} label={t("platformIdentity.clusters.copyNodeUuid")} />
                  </span>
                }
              />
              <ReviewRow label={t("platformIdentity.clusters.kind")} value={inv.kind} />
              <ReviewRow label={t("common.status")} value={<StatusBadge status={inv.status} />} />
              <ReviewRow
                label={t("platformIdentity.clusters.agentUrl")}
                value={<span className="font-mono text-xs">{inv.agent_url || "—"}</span>}
              />
              <ReviewRow
                label={t("platformIdentity.clusters.colExpires")}
                value={formatAbsolute(inv.expires_at_unix_ms)}
              />
            </ReviewGroup>

            <DialogFooter className="pt-2">
              {inv.status.toLowerCase() === "pending" ? (
                <Button variant="destructive" onClick={() => onRevoke(inv.id, inv.name)}>
                  {t("platformIdentity.clusters.revokeInvitation")}
                </Button>
              ) : null}
              <Button variant="outline" onClick={onClose}>
                {t("common.close")}
              </Button>
            </DialogFooter>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}

function CreateClusterDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const { t } = useI18n();
  const { toast } = useToast();
  const createCluster = useCreateCluster();
  const [name, setName] = React.useState("");

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim() || createCluster.isPending) return;
    createCluster.mutate(name.trim(), {
      onSuccess: () => {
        toast({
          title: t("platformIdentity.clusters.toastCreatedTitle"),
          description: t("platformIdentity.clusters.toastCreatedDesc", { name: name.trim() }),
        });
        setName("");
        onOpenChange(false);
      },
      onError: (error) =>
        toast({
          variant: "destructive",
          title: t("platformIdentity.clusters.toastCreateErrorTitle"),
          description: error instanceof Error ? error.message : t("platformIdentity.clusters.requestRefused"),
        }),
    });
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t("platformIdentity.clusters.newCluster")}</DialogTitle>
          <DialogDescription>{t("platformIdentity.clusters.createClusterDesc")}</DialogDescription>
        </DialogHeader>
        <form onSubmit={handleSubmit} className="space-y-4">
          <Field label={t("platformIdentity.clusters.clusterNameLabel")} htmlFor="cluster-name" required>
            <Input
              id="cluster-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={t("platformIdentity.clusters.clusterNamePlaceholder")}
            />
          </Field>
          <DialogFooter className="pt-2">
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              {t("common.cancel")}
            </Button>
            <Button type="submit" disabled={!name.trim() || createCluster.isPending}>
              {createCluster.isPending ? t("common.creating") : t("platformIdentity.clusters.createCluster")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function InviteNodeDialog({
  clusterId,
  clusterName,
  open,
  onOpenChange,
  onCreated,
}: {
  clusterId: string;
  clusterName: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreated: (created: InvitationCreated) => void;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const createInvitation = useCreateInvitation(clusterId);
  const [name, setName] = React.useState("");
  const [kind, setKind] = React.useState<NodeKind>("remote");
  const [agentUrl, setAgentUrl] = React.useState("https://");

  const needsUrl = kind === "remote";
  const valid = name.trim().length > 0 && (!needsUrl || agentUrl.trim().length > 8);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!valid || createInvitation.isPending) return;
    createInvitation.mutate(
      {
        name: name.trim(),
        kind,
        agentUrl: needsUrl ? agentUrl.trim() : null,
      },
      {
        onSuccess: (created) => {
          onCreated(created);
          setName("");
          setAgentUrl("https://");
          onOpenChange(false);
        },
        onError: (error) =>
          toast({
            variant: "destructive",
            title: t("platformIdentity.clusters.toastInviteErrorTitle"),
            description: error instanceof Error ? error.message : t("platformIdentity.clusters.toastInviteErrorDesc"),
          }),
      }
    );
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{t("platformIdentity.clusters.inviteDialogTitle", { name: clusterName })}</DialogTitle>
          <DialogDescription>{t("platformIdentity.clusters.inviteDialogDesc")}</DialogDescription>
        </DialogHeader>
        <form onSubmit={handleSubmit} className="space-y-4">
          <Field label={t("platformIdentity.clusters.nodeNameLabel")} htmlFor="invite-node-name" required>
            <Input
              id="invite-node-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={t("platformIdentity.clusters.nodeNamePlaceholder")}
            />
          </Field>

          <Field
            label={t("platformIdentity.clusters.connectionKind")}
            hint={
              kind === "remote"
                ? t("platformIdentity.clusters.kindRemoteHint")
                : t("platformIdentity.clusters.kindLocalHint")
            }
          >
            <SegmentedControl
              ariaLabel={t("platformIdentity.clusters.connectionKind")}
              value={kind}
              onChange={(v) => setKind(v as NodeKind)}
              options={[
                { value: "remote", label: t("platformIdentity.clusters.kindRemote") },
                { value: "local", label: t("platformIdentity.clusters.kindLocal") },
              ]}
            />
          </Field>

          {needsUrl ? (
            <Field
              label={t("platformIdentity.clusters.agentUrl")}
              htmlFor="invite-agent-url"
              hint={t("platformIdentity.clusters.agentUrlHint")}
              required
            >
              <Input
                id="invite-agent-url"
                value={agentUrl}
                onChange={(e) => setAgentUrl(e.target.value)}
                placeholder={t("platformIdentity.clusters.agentUrlPlaceholder")}
                className="font-mono text-xs"
              />
            </Field>
          ) : null}

          <DialogFooter className="pt-2">
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              {t("common.cancel")}
            </Button>
            <Button type="submit" disabled={!valid || createInvitation.isPending}>
              {createInvitation.isPending
                ? t("platformIdentity.clusters.generating")
                : t("platformIdentity.clusters.generateInvitation")}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
