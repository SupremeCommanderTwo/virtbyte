"use client";

import * as React from "react";
import { ArrowRight, Loader2, ShieldAlert, Wrench } from "lucide-react";
import type { HostEvacuateView } from "@/api/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { useToast } from "@/hooks/use-toast";
import {
  useApplyHostPatches,
  useCheckHostPatches,
  useEvacuateNode,
  useHostPatchRuns,
} from "@/queries/enterprise";
import { Field } from "./form-bits";
import { useI18n } from "./i18n-provider";
import { StatusBadge } from "./status-badge";

export function NodeLifecycleCard({
  nodeId,
  maintenance,
  configurationVersion,
}: {
  nodeId: string;
  maintenance: boolean;
  configurationVersion: number;
}) {
  const { t, formatAge } = useI18n();
  const { toast } = useToast();
  const [drainReason, setDrainReason] = React.useState(() => t("coreUi.nodeLifecycle.defaultReason"));
  const [strategy, setStrategy] = React.useState<"auto" | "migrate" | "shutdown">("auto");
  const [lastEvacuation, setLastEvacuation] = React.useState<HostEvacuateView | null>(null);
  const evacuate = useEvacuateNode();
  const checkPatches = useCheckHostPatches();
  const applyPatches = useApplyHostPatches();
  const runsQuery = useHostPatchRuns(nodeId);

  return (
    <div className="space-y-4 rounded-xl border bg-card p-5">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Wrench className="size-4 text-primary" aria-hidden="true" />
          <span className="text-sm font-medium">{t("coreUi.nodeLifecycle.title")}</span>
        </div>
        <Badge variant="outline" className="font-mono text-[11px]">
          {maintenance ? t("coreUi.nodeLifecycle.drainedMaint") : t("coreUi.nodeLifecycle.active")}
        </Badge>
      </div>

      <div className="flex flex-wrap items-end gap-2">
        <Field label={t("coreUi.nodeLifecycle.evacuationReason")} className="min-w-48 flex-1">
          <Input value={drainReason} onChange={(e) => setDrainReason(e.target.value)} />
        </Field>
        <Field label={t("coreUi.nodeLifecycle.strategyLabel")} className="w-56">
          <Select value={strategy} onValueChange={(v) => setStrategy(v as "auto" | "migrate" | "shutdown")}>
            <SelectTrigger>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="auto">{t("coreUi.nodeLifecycle.strategyAuto")}</SelectItem>
              <SelectItem value="migrate">{t("coreUi.nodeLifecycle.strategyMigrate")}</SelectItem>
              <SelectItem value="shutdown">{t("coreUi.nodeLifecycle.strategyShutdown")}</SelectItem>
            </SelectContent>
          </Select>
        </Field>
        <Button
          size="sm"
          variant="outline"
          disabled={evacuate.isPending}
          onClick={() =>
            evacuate.mutate(
              { nodeId, reason: drainReason, expectedVersion: configurationVersion, dryRun: true, strategy },
              {
                onSuccess: (res) => {
                  setLastEvacuation(res);
                  toast({
                    title: t("coreUi.nodeLifecycle.dryRunTitle"),
                    description: t("coreUi.nodeLifecycle.dryRunDesc", {
                      migrated: res.planned_moves?.filter((m) => m.status === "planned").length ?? 0,
                      count: res.remaining_running.length,
                    }),
                  });
                },
                onError: (e) =>
                  toast({ variant: "destructive", title: t("coreUi.nodeLifecycle.dryRunError"), description: e.message }),
              }
            )
          }
        >
          {t("coreUi.nodeLifecycle.dryRunBtn")}
        </Button>
        <Button
          size="sm"
          disabled={evacuate.isPending || drainReason.trim().length < 3}
          onClick={() =>
            evacuate.mutate(
              { nodeId, reason: drainReason, expectedVersion: configurationVersion, dryRun: false, strategy },
              {
                onSuccess: (res) => {
                  setLastEvacuation(res);
                  toast({
                    title: t("coreUi.nodeLifecycle.evacuatedTitle"),
                    description: t("coreUi.nodeLifecycle.evacuatedDesc", {
                      migrated: res.migrated_vms?.length ?? 0,
                      count: res.drained_vms.length,
                      ready: String(res.maintenance_ready),
                    }),
                  });
                },
                onError: (e) =>
                  toast({ variant: "destructive", title: t("coreUi.nodeLifecycle.evacuateError"), description: e.message }),
              }
            )
          }
        >
          {evacuate.isPending ? <Loader2 className="size-3.5 animate-spin" /> : null}
          {t("coreUi.nodeLifecycle.evacuateBtn")}
        </Button>
      </div>

      {lastEvacuation && (lastEvacuation.planned_moves?.length ?? 0) > 0 ? (
        <div className="space-y-1.5 rounded-lg border bg-muted/20 p-3 text-xs">
          <p className="font-medium text-muted-foreground">{t("coreUi.nodeLifecycle.movesHeading")}</p>
          {lastEvacuation.planned_moves!.map((move) => (
            <div key={move.vm_id} className="flex items-center justify-between gap-2">
              <span className="flex items-center gap-1.5 font-medium">
                {move.vm_name}
                <ArrowRight className="size-3 text-muted-foreground" aria-hidden="true" />
                <span className="text-muted-foreground">
                  {move.target_node_name ?? t("coreUi.nodeLifecycle.unplacedTarget")}
                </span>
              </span>
              <StatusBadge status={move.status} />
            </div>
          ))}
        </div>
      ) : null}

      <div className="flex flex-wrap items-center gap-2 border-t pt-3">
        <Button
          size="sm"
          variant="outline"
          disabled={checkPatches.isPending}
          onClick={() =>
            checkPatches.mutate(nodeId, {
              onSuccess: (info) =>
                toast({
                  title: t("coreUi.nodeLifecycle.patchCheckTitle"),
                  description: t("coreUi.nodeLifecycle.patchCheckDesc", {
                    driver: info.driver,
                    kernel: info.kernel_release,
                  }),
                }),
              onError: (e) =>
                toast({ variant: "destructive", title: t("coreUi.nodeLifecycle.patchCheckError"), description: e.message }),
            })
          }
        >
          {t("coreUi.nodeLifecycle.inspectBtn")}
        </Button>
        <Button
          size="sm"
          variant="outline"
          disabled={applyPatches.isPending || !maintenance}
          onClick={() =>
            applyPatches.mutate(
              { nodeId, stage: "stage", notes: t("coreUi.nodeLifecycle.stageNotes") },
              {
                onSuccess: (run) =>
                  toast({
                    title: t("coreUi.nodeLifecycle.patchStageTitle"),
                    description: t("coreUi.nodeLifecycle.patchStageDesc", { state: run.state }),
                  }),
                onError: (e) =>
                  toast({ variant: "destructive", title: t("coreUi.nodeLifecycle.patchStageError"), description: e.message }),
              }
            )
          }
        >
          <ShieldAlert className="size-3.5" aria-hidden="true" />
          {t("coreUi.nodeLifecycle.stageBtn")}
        </Button>
      </div>

      {(runsQuery.data ?? []).length > 0 ? (
        <div className="space-y-1.5 border-t pt-3 text-xs">
          <p className="font-medium text-muted-foreground">{t("coreUi.nodeLifecycle.recentRuns")}</p>
          {(runsQuery.data ?? []).slice(0, 4).map((run) => (
            <div key={run.id} className="flex items-center justify-between font-mono text-[11px]">
              <span>
                {run.action} · {run.state}
              </span>
              <span className="text-muted-foreground">{formatAge(run.created_at_unix_ms)}</span>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}
