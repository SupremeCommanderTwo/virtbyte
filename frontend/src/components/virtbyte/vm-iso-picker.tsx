"use client";

import * as React from "react";
import type { ManagedVm } from "@/api/types";
import { Button } from "@/components/ui/button";
import { useToast } from "@/hooks/use-toast";
import { useAttachIso, useIsos } from "@/queries/storage-ops";
import { useBrowserIsoActive } from "./browser-iso";
import { useI18n } from "./i18n-provider";
import { ResourceSelect } from "./resource-select";

export function VmIsoPicker({ projectId, vm }: { projectId: string; vm: ManagedVm }) {
  const { t, formatBytes } = useI18n();
  const { toast } = useToast();
  const isosQuery = useIsos(projectId);
  const attachIso = useAttachIso(projectId, vm);
  const browserIsoActive = useBrowserIsoActive(projectId, vm.id);
  const [selectedIsoId, setSelectedIsoId] = React.useState<string | null>(null);
  const effectiveIsoId = selectedIsoId ?? vm.iso_image_id ?? "none";
  const readyIsos = (isosQuery.data ?? []).filter((iso) => iso.state === "READY");
  const disabled = browserIsoActive || attachIso.isPending || vm.active_task_id != null || Boolean(vm.deleted_at_unix_ms) || !vm.adopted;
  return (
    <div className="flex flex-col gap-2 sm:flex-row">
      <ResourceSelect
        value={effectiveIsoId}
        disabled={disabled}
        onValueChange={setSelectedIsoId}
        className="flex-1"
        placeholder={t("vmOps.storage.noIsoPlaceholder")}
        options={[
          { value: "none", label: t("vmOps.storage.ejectIsoOption") },
          ...readyIsos.map((iso) => ({ value: iso.id, label: `${iso.name} (${formatBytes(iso.size_bytes)})` })),
        ]}
      />
      <Button
        type="button"
        size="sm"
        disabled={disabled}
        onClick={() =>
          attachIso.mutate(effectiveIsoId === "none" ? null : effectiveIsoId, {
            onSuccess: () => {
              setSelectedIsoId(null);
              toast({ title: t("vmOps.storage.isoQueued") });
            },
            onError: (err) =>
              toast({
                variant: "destructive",
                title: t("vmOps.storage.isoRefused"),
                description: err instanceof Error ? err.message : t("vmOps.storage.isoFailedFallback"),
              }),
          })
        }
      >
        {t("vmOps.storage.applyCdrom")}
      </Button>
    </div>
  );
}
