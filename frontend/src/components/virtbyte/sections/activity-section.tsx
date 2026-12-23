"use client";

import * as React from "react";
import { Activity, Loader2 } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useComputeEvents, useManagedVms } from "@/queries/compute";
import { CopyButton } from "../copy-button";
import { QueryErrorState } from "@/components/virtbyte/query-error-state";
import { EmptyState } from "../empty-state";
import { useI18n } from "../i18n-provider";
import { SectionHeader } from "../section-header";

export function ActivitySection({ projectId }: { projectId: string }) {
  const { t, formatAbsolute, formatAge } = useI18n();
  const eventsQuery = useComputeEvents(projectId);
  const vmsQuery = useManagedVms(projectId);

  const vmById = React.useMemo(
    () => new Map((vmsQuery.data ?? []).map((vm) => [vm.id, vm.display_name])),
    [vmsQuery.data]
  );

  const events = React.useMemo(
    () => eventsQuery.data?.pages.flatMap((page) => page.items) ?? [],
    [eventsQuery.data]
  );

  return (
    <div className="space-y-5">
      <SectionHeader
        eyebrow={t("sections.eyebrows.operations")}
        title={t("nav.sections.activity")}
        description={t("sections.descriptions.activity")}
      />

      <Card>
        <CardHeader className="border-b pb-4">
          <CardTitle>{t("opsSecurity.activity.cardTitle")}</CardTitle>
          <CardDescription>{t("opsSecurity.activity.cardDesc")}</CardDescription>
        </CardHeader>
        <CardContent className="p-0">
          {eventsQuery.isError && <QueryErrorState query={eventsQuery} />}
          {eventsQuery.isError && eventsQuery.data === undefined ? null : eventsQuery.isLoading ? (
            <div className="flex items-center justify-center gap-2 py-12 text-sm text-muted-foreground">
              <Loader2 className="size-4 animate-spin" aria-hidden="true" />
              {t("opsSecurity.activity.loading")}
            </div>
          ) : events.length === 0 ? (
            <EmptyState
              icon={Activity}
              title={t("opsSecurity.activity.emptyTitle")}
              description={t("opsSecurity.activity.emptyDesc")}
            />
          ) : (
            <>
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="pl-6">{t("opsSecurity.activity.colAction")}</TableHead>
                    <TableHead>{t("opsSecurity.activity.colActor")}</TableHead>
                    <TableHead>{t("opsSecurity.activity.colTarget")}</TableHead>
                    <TableHead>{t("opsSecurity.activity.colDetails")}</TableHead>
                    <TableHead className="pr-6 text-right">{t("opsSecurity.activity.colTime")}</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {events.map((event) => {
                    const detailEntries = Object.entries(event.details);
                    const vmLabel = event.vm_id ? vmById.get(event.vm_id) ?? event.vm_id.slice(0, 8) : "—";

                    return (
                      <TableRow key={event.id}>
                        <TableCell className="pl-6">
                          <div className="flex items-center gap-1.5">
                            <Badge variant="secondary" className="font-mono text-[11px]">
                              {event.action}
                            </Badge>
                            <CopyButton
                              value={event.request_id}
                              label={t("opsSecurity.activity.copyRequestId", { id: event.request_id })}
                            />
                          </div>
                        </TableCell>
                        <TableCell className="text-sm text-foreground">{event.actor}</TableCell>
                        <TableCell className="text-sm text-muted-foreground">{vmLabel}</TableCell>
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
                      ? t("opsSecurity.activity.loadingMore")
                      : t("opsSecurity.activity.loadOlder")}
                  </Button>
                </div>
              ) : null}
            </>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
