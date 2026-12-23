"use client";

import type { LucideIcon } from "lucide-react";
import { Progress } from "@/components/ui/progress";
import { cn } from "@/lib/utils";
import { pct } from "@/lib/format";
import { useI18n } from "./i18n-provider";

interface StatCardProps {
  label: string;
  value: string;
  icon: LucideIcon;
  hint?: string;
  used?: number;
  total?: number;
  className?: string;
}

export function StatCard({
  label,
  value,
  icon: Icon,
  hint,
  used,
  total,
  className,
}: StatCardProps) {
  const { t } = useI18n();
  const hasProgress = typeof used === "number" && typeof total === "number" && total > 0;
  const usage = hasProgress ? pct(used!, total!) : 0;

  return (
    <div
      data-slot="stat-card"
      className={cn(
        "min-w-0 rounded-lg border bg-card p-4",
        className
      )}
    >
      <div className="flex items-center justify-between gap-2">
        <p className="min-w-0 text-xs font-medium text-muted-foreground">{label}</p>
        <div className="flex size-7 shrink-0 items-center justify-center rounded-sm border bg-muted/50 text-primary">
          <Icon className="size-4" aria-hidden="true" />
        </div>
      </div>
      <p className="mt-1 break-words font-mono text-[21px] font-medium leading-tight tracking-tight text-foreground sm:text-[23px]">
        {value}
      </p>
      {hasProgress ? (
        <div className="mt-3 space-y-1.5">
          <Progress
            value={usage}
            className="vb-capacity-meter h-2 rounded-sm"
            aria-label={t("coreUi.statCard.usageAria", { label })}
          />
          {hint ? (
            <p className="text-xs text-muted-foreground">{hint}</p>
          ) : null}
        </div>
      ) : hint ? (
        <p className="mt-3 text-xs text-muted-foreground">{hint}</p>
      ) : null}
    </div>
  );
}
