"use client";

import { Progress } from "@/components/ui/progress";
import { pct } from "@/lib/format";
import { cn } from "@/lib/utils";
import { useI18n } from "./i18n-provider";

interface FreeSpaceProps {
  freeBytes: number | null | undefined;
  capacityBytes: number | null | undefined;
  healthy: boolean;
  compact?: boolean;
}

export function FreeSpace({ freeBytes, capacityBytes, healthy, compact = false }: FreeSpaceProps) {
  const { formatBytes } = useI18n();

  if (freeBytes == null || !capacityBytes) {
    return <span className="text-xs text-muted-foreground">—</span>;
  }

  const freePct = pct(freeBytes, capacityBytes);
  const ok = healthy && freePct >= 15;

  return (
    <div className={cn("space-y-1.5", compact ? "min-w-28" : "min-w-40")}>
      <div className="flex items-baseline justify-between gap-2">
        <span className="font-mono text-[13px] font-medium tabular-nums text-foreground">{formatBytes(freeBytes)}</span>
        {!compact ? (
          <span className="text-xs tabular-nums text-muted-foreground">/ {formatBytes(capacityBytes)}</span>
        ) : null}
      </div>
      <Progress
        value={freePct}
        aria-label={`${formatBytes(freeBytes)} / ${formatBytes(capacityBytes)}`}
        className={cn(
          "h-1.5",
          ok ? "[&>[data-slot=progress-indicator]]:bg-status-good" : "[&>[data-slot=progress-indicator]]:bg-status-warning"
        )}
      />
    </div>
  );
}
