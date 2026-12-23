"use client";

import { ResourceSelect } from "@/components/virtbyte/resource-select";
import * as React from "react";
import { Activity, Loader2, Search } from "lucide-react";
import type { EventKind } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useClusters } from "@/queries/clusters";
import { useEvents } from "@/queries/inventory";
import { useLiveEvents } from "@/queries/live-events";
import { useNodes } from "@/queries/nodes";
import { useSearchLogs } from "@/queries/operations-ha";
import { CopyButton } from "../copy-button";
import { QueryErrorState } from "@/components/virtbyte/query-error-state";
import { EmptyState } from "../empty-state";
import { useI18n } from "../i18n-provider";
import { SectionHeader } from "../section-header";

const EVENT_KIND_VALUES: EventKind[] = [
  "vm.discovered",
  "vm.removed",
  "vm.state_changed",
  "node.connection_lost",
  "node.connection_restored",
];

export function EventsSection() {
  const { t, formatAbsolute, formatAge } = useI18n();
  const eventKinds = React.useMemo<Array<{ value: "all" | EventKind; label: string }>>(
    () => [
      { value: "all", label: t("platformIdentity.events.allEventKinds") },
      ...EVENT_KIND_VALUES.map((kind) => ({ value: kind, label: kind })),
    ],
    [t]
  );
  const [clusterId, setClusterId] = React.useState("all");
  const [nodeId, setNodeId] = React.useState("all");
  const [kind, setKind] = React.useState<"all" | EventKind>("all");
  const [logFilter, setLogFilter] = React.useState("");

  const clustersQuery = useClusters();
  const nodesQuery = useNodes(clusterId === "all" ? undefined : clusterId);
  const liveFeed = useLiveEvents({ admin: true, replay: 15 });
  const eventsQuery = useEvents({
    clusterId: clusterId === "all" ? undefined : clusterId,
    kind: kind === "all" ? undefined : kind,
    nodeId: nodeId === "all" ? undefined : nodeId,
  });
  const logsQuery = useSearchLogs(logFilter);

  const clusters = clustersQuery.data ?? [];
  const nodes = nodesQuery.data ?? [];
  const events = React.useMemo(
    () => eventsQuery.data?.pages.flatMap((page) => page.items) ?? [],
    [eventsQuery.data]
  );

  return (
    <div className="space-y-6">
      <SectionHeader
        eyebrow={t("sections.eyebrows.discovery")}
        title={t("nav.sections.events")}
        description={t("sections.descriptions.events")}
        actions={
          <Badge variant={liveFeed.status === "live" ? "default" : "outline"} className="gap-1.5 font-mono text-[11px]">
            <span
              className={
                liveFeed.status === "live"
                  ? "size-2 rounded-full bg-status-good animate-pulse"
                  : "size-2 rounded-full bg-muted-foreground/60"
              }
              aria-hidden="true"
            />
            {liveFeed.status === "live"
              ? t("platformIdentity.events.liveStream")
              : liveFeed.status === "connecting"
                ? t("platformIdentity.events.connecting")
                : t("platformIdentity.events.streamIdle")}
          </Badge>
        }
      />

      {liveFeed.events.length > 0 ? (
        <Card className="border-primary/20 bg-primary/5">
          <CardHeader className="pb-2">
            <CardTitle className="text-sm">{t("platformIdentity.events.liveCardTitle")}</CardTitle>
            <CardDescription>{t("platformIdentity.events.liveCardDesc")}</CardDescription>
          </CardHeader>
          <CardContent className="flex flex-wrap gap-2">
            {liveFeed.events.slice(0, 6).map((item) => (
              <Badge key={item.seq} variant="secondary" className="gap-1.5 font-mono text-[11px]">
                <span>{item.domain_name ?? item.domain_uuid?.slice(0, 8) ?? item.node_id.slice(0, 8)}</span>
                <span className="text-muted-foreground">→</span>
                <span>{item.lifecycle ?? item.kind}</span>
              </Badge>
            ))}
          </CardContent>
        </Card>
      ) : null}

      <Tabs defaultValue="events" className="space-y-6">
        <TabsList>
          <TabsTrigger value="events">{t("platformIdentity.events.tabEvents")}</TabsTrigger>
          <TabsTrigger value="logs">{t("platformIdentity.events.tabLogs")}</TabsTrigger>
        </TabsList>

        <TabsContent value="events" className="space-y-6">
          <div className="grid gap-3 sm:grid-cols-3">
            <ResourceSelect
              value={clusterId}
              onValueChange={(value) => {
                setClusterId(value);
                setNodeId("all");
              }}
              placeholder={t("platformIdentity.events.allClusters")}
              options={[
                { value: "all", label: t("platformIdentity.events.allClusters") },
                ...clusters.map((cluster) => ({ value: cluster.id, label: cluster.name })),
              ]}
            />

            <ResourceSelect
              value={nodeId}
              onValueChange={setNodeId}
              placeholder={t("platformIdentity.events.allNodes")}
              options={[
                { value: "all", label: t("platformIdentity.events.allNodes") },
                ...nodes.map((node) => ({
                  value: node.id,
                  label: node.name,
                  filters: { [t("common.status")]: node.status, [t("nav.sections.clusters")]: node.cluster_name },
                  keywords: [node.hostname ?? ""],
                })),
              ]}
            />

            <Select value={kind} onValueChange={(v) => setKind(v as "all" | EventKind)}>
              <SelectTrigger>
                <SelectValue placeholder={t("platformIdentity.events.allEventKinds")} />
              </SelectTrigger>
              <SelectContent>
                {eventKinds.map((item) => (
                  <SelectItem key={item.value} value={item.value}>
                    {item.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <Card>
            <CardHeader className="border-b pb-4">
              <CardTitle>{t("platformIdentity.events.feedTitle")}</CardTitle>
              <CardDescription>{t("platformIdentity.events.feedDesc")}</CardDescription>
            </CardHeader>
            <CardContent className="p-0">
              {eventsQuery.isError && <QueryErrorState query={eventsQuery} />}
              {eventsQuery.isError && eventsQuery.data === undefined ? null : eventsQuery.isLoading ? (
                <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground">
                  <Loader2 className="size-4 animate-spin" aria-hidden="true" />
                  {t("platformIdentity.events.loadingEvents")}
                </div>
              ) : events.length === 0 ? (
                <EmptyState
                  icon={Activity}
                  title={t("platformIdentity.events.emptyEventsTitle")}
                  description={t("platformIdentity.events.emptyEventsDesc")}
                />
              ) : (
                <>
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead className="pl-6">{t("platformIdentity.events.colKind")}</TableHead>
                        <TableHead>{t("platformIdentity.events.colNode")}</TableHead>
                        <TableHead>{t("platformIdentity.events.colDomainUuid")}</TableHead>
                        <TableHead>{t("platformIdentity.events.colDetails")}</TableHead>
                        <TableHead className="pr-6 text-right">{t("platformIdentity.events.colRecorded")}</TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {events.map((event) => {
                        const detailEntries = Object.entries(event.details);
                        return (
                          <TableRow key={event.id}>
                            <TableCell className="pl-6">
                              <Badge variant="outline" className="font-mono text-[11px]">
                                {event.kind}
                              </Badge>
                            </TableCell>
                            <TableCell className="text-foreground">{event.node_name}</TableCell>
                            <TableCell>
                              {event.domain_uuid ? (
                                <div className="flex items-center gap-1 font-mono text-[11px] text-muted-foreground">
                                  <span>{event.domain_uuid.slice(0, 8)}</span>
                                  <CopyButton
                                    value={event.domain_uuid}
                                    label={t("platformIdentity.events.copyDomainUuid", { id: event.domain_uuid })}
                                  />
                                </div>
                              ) : (
                                <span className="text-xs text-muted-foreground">—</span>
                              )}
                            </TableCell>
                            <TableCell className="max-w-md font-mono text-[11px] text-muted-foreground">
                              {detailEntries.length === 0
                                ? "—"
                                : detailEntries
                                    .map(([key, value]) => `${key}=${typeof value === "string" ? value : JSON.stringify(value)}`)
                                    .join(" · ")}
                            </TableCell>
                            <TableCell
                              className="pr-6 text-right text-xs text-muted-foreground"
                              title={formatAbsolute(event.recorded_at_unix_ms)}
                            >
                              {formatAge(event.recorded_at_unix_ms)}
                            </TableCell>
                          </TableRow>
                        );
                      })}
                    </TableBody>
                  </Table>

                  {eventsQuery.hasNextPage ? (
                    <div className="flex justify-center border-t py-4">
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={() => eventsQuery.fetchNextPage()}
                        disabled={eventsQuery.isFetchingNextPage}
                      >
                        {eventsQuery.isFetchingNextPage
                          ? t("platformIdentity.events.loadingMore")
                          : t("platformIdentity.events.loadOlderEvents")}
                      </Button>
                    </div>
                  ) : null}
                </>
              )}
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="logs">
          <Card>
            <CardHeader className="flex flex-col gap-3 border-b pb-4 sm:flex-row sm:items-center sm:justify-between">
              <div>
                <CardTitle>{t("platformIdentity.events.logsTitle")}</CardTitle>
                <CardDescription>{t("platformIdentity.events.logsDesc")}</CardDescription>
              </div>
              <div className="flex items-center gap-2">
                <Search className="size-4 text-muted-foreground" aria-hidden="true" />
                <Input
                  value={logFilter}
                  onChange={(e) => setLogFilter(e.target.value)}
                  placeholder={t("platformIdentity.events.logsPlaceholder")}
                  className="w-64"
                />
              </div>
            </CardHeader>
            <CardContent className="p-0">
              {(logsQuery.data ?? []).length === 0 ? (
                <EmptyState
                  icon={Search}
                  title={t("platformIdentity.events.emptyLogsTitle")}
                  description={t("platformIdentity.events.emptyLogsDesc")}
                />
              ) : (
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead className="pl-6">{t("platformIdentity.events.colSource")}</TableHead>
                      <TableHead>{t("platformIdentity.events.colActor")}</TableHead>
                      <TableHead>{t("platformIdentity.events.colSummary")}</TableHead>
                      <TableHead className="pr-6 text-right">{t("platformIdentity.events.colWhen")}</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {(logsQuery.data ?? []).slice(0, 30).map((entry) => (
                      <TableRow key={entry.id}>
                        <TableCell className="pl-6 font-mono text-xs">{entry.source}</TableCell>
                        <TableCell className="font-mono text-xs">{entry.actor}</TableCell>
                        <TableCell className="text-xs">{entry.summary}</TableCell>
                        <TableCell className="pr-6 text-right text-xs text-muted-foreground">
                          {formatAge(entry.recorded_at_unix_ms)}
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              )}
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>
    </div>
  );
}
