"use client";

import * as React from "react";
import { Play, RotateCw, Zap } from "lucide-react";
import type { ManagedVm } from "@/api/types";
import { Button } from "@/components/ui/button";
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from "@/components/ui/alert-dialog";
import { Input } from "@/components/ui/input";
import { useToast } from "@/hooks/use-toast";
import { useVmAction } from "@/queries/compute";
import { useManageVm } from "@/queries/management";
import { useBrowserIsoSession } from "./browser-iso";
import { useI18n } from "./i18n-provider";

export function VmPowerControls({ projectId, vm, canOperate, canForce, showStart = false }: {
  projectId: string;
  vm: ManagedVm;
  canOperate: boolean;
  canForce: boolean;
  showStart?: boolean;
}) {
  const { t } = useI18n();
  const { toast } = useToast();
  const action = useVmAction(projectId);
  const media = useBrowserIsoSession(projectId)(vm.id);
  const management = useManageVm(projectId, vm);
  const [confirm, setConfirm] = React.useState(false);
  const [reason, setReason] = React.useState("");
  const valid = vm.adopted && !vm.deleted_at_unix_ms && !vm.stale;
  const running = vm.observed_state === "running" || vm.observed_state === "paused";
  const canGracefullyReboot = vm.observed_state === "running";
  const busy = Boolean(vm.active_task_id) || action.isPending || management.isPending;
  const reportFailure = (error: Error) => toast({ title: t("computeCatalog.workloads.powerRefusedTitle"), description: error.message, variant: "destructive" });

  function power(operation: "start" | "reboot") {
    action.mutate({ vm, operation, browserMediaSessionId: operation === "start" && media?.phase === "staged" ? media.sessionId : undefined }, {
      onSuccess: () => toast({ title: t("coreUi.console.powerQueued"), description: vm.display_name }),
      onError: reportFailure,
    });
  }

  function forceReboot() {
    management.mutate({ kind: "force-reboot", reason: reason.trim() }, {
      onSuccess: () => toast({ title: t("coreUi.console.powerQueued"), description: vm.display_name }),
      onError: reportFailure,
    });
    setConfirm(false);
    setReason("");
  }

  return <>
    {showStart && !running && <Button size="sm" variant="outline" disabled={!valid || !canOperate || busy || media?.phase === "connecting" || media?.phase === "ejecting" || vm.observed_state !== "stopped"} onClick={() => power("start")}>
      <Play className="size-3.5" aria-hidden="true" />{t("workloads.startVm")}
    </Button>}
    <Button size="sm" variant="outline" disabled={!canOperate || !valid || !canGracefullyReboot || busy} onClick={() => power("reboot")}>
      <RotateCw className="size-3.5" aria-hidden="true" />{t("coreUi.console.reboot")}
    </Button>
    {canForce && vm.origin === "provisioned" && <Button size="sm" variant="outline" className="text-destructive" disabled={!valid || !running || busy} onClick={() => setConfirm(true)}>
      <Zap className="size-3.5" aria-hidden="true" />{t("coreUi.console.forceReboot")}
    </Button>}
    <AlertDialog open={confirm} onOpenChange={setConfirm}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{t("coreUi.console.forceReboot")}</AlertDialogTitle>
          <AlertDialogDescription>{t("coreUi.console.forceRebootWarning", { name: vm.display_name })}</AlertDialogDescription>
        </AlertDialogHeader>
        <Input aria-label={t("coreUi.console.forceRebootReason")} placeholder={t("coreUi.console.forceRebootReason")} value={reason} onChange={(event) => setReason(event.target.value)} maxLength={512} />
        <AlertDialogFooter>
          <AlertDialogCancel>{t("common.cancel")}</AlertDialogCancel>
          <AlertDialogAction disabled={!reason.trim()} onClick={forceReboot}>{t("coreUi.console.forceReboot")}</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  </>;
}
