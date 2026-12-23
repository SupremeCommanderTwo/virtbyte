"use client";

import { Badge } from "@/components/ui/badge";
import type { MessageKey } from "@/lib/i18n";
import { cn } from "@/lib/utils";
import { useI18n } from "./i18n-provider";

type BadgeStyle = {
  labelKey: MessageKey;
  className: string;
};

const GOOD = "border-status-good/25 bg-status-good/10 text-status-good";
const WARN = "border-status-warning/25 bg-status-warning/10 text-status-warning";
const BAD = "border-status-bad/25 bg-status-bad/10 text-status-bad";
const MUTED = "border-status-muted/25 bg-status-muted/10 text-status-muted";
const INFO = "border-status-info/25 bg-status-info/10 text-status-info";

const STYLES: Record<string, BadgeStyle> = {
  running: { labelKey: "status.running", className: GOOD },
  paused: { labelKey: "status.paused", className: WARN },
  shutting_down: { labelKey: "status.shutting_down", className: WARN },
  stopped: { labelKey: "status.stopped", className: MUTED },
  crashed: { labelKey: "status.crashed", className: BAD },
  unknown: { labelKey: "status.unknown", className: MUTED },
  adopted: { labelKey: "status.adopted", className: INFO },

  joining: { labelKey: "status.joining", className: MUTED },
  online: { labelKey: "status.online", className: GOOD },
  degraded: { labelKey: "status.degraded", className: WARN },
  suspect: { labelKey: "status.suspect", className: WARN },
  offline: { labelKey: "status.offline", className: BAD },
  revoked: { labelKey: "status.revoked", className: BAD },

  queued: { labelKey: "status.queued", className: MUTED },
  restoring: { labelKey: "status.restoring", className: WARN },
  pending: { labelKey: "status.pending", className: MUTED },
  waiting: { labelKey: "status.waiting", className: WARN },
  succeeded: { labelKey: "status.succeeded", className: GOOD },
  failed: { labelKey: "status.failed", className: BAD },
  superseded: { labelKey: "status.superseded", className: MUTED },
  recovery_required: { labelKey: "status.recovery_required", className: BAD },
  ready: { labelKey: "status.ready", className: GOOD },
  uploading: { labelKey: "status.uploading", className: WARN },
  validating: { labelKey: "status.validating", className: WARN },
  creating: { labelKey: "status.creating", className: WARN },
  deleting: { labelKey: "status.deleting", className: WARN },
  reserved: { labelKey: "status.reserved", className: WARN },
  retained: { labelKey: "status.retained", className: WARN },
  released: { labelKey: "status.released", className: MUTED },

  building: { labelKey: "status.building", className: WARN },
  inactive: { labelKey: "status.inactive", className: MUTED },
  inaccessible: { labelKey: "status.inaccessible", className: BAD },
  active: { labelKey: "status.active", className: GOOD },
  expired: { labelKey: "status.expired", className: MUTED },
  stale: { labelKey: "status.stale", className: WARN },
  maintenance: { labelKey: "status.maintenance", className: WARN },

  power_mismatch: { labelKey: "status.power_mismatch", className: WARN },
  missing_domain: { labelKey: "status.missing_domain", className: BAD },
  size_mismatch: { labelKey: "status.size_mismatch", className: WARN },
  unexpected_domain: { labelKey: "status.unexpected_domain", className: WARN },
};

export function StatusBadge({
  status,
  className,
  labelOverride,
}: {
  status: string;
  className?: string;
  labelOverride?: string;
}) {
  const { t } = useI18n();
  const key = status.toLowerCase().replace(/\s+/g, "_");
  const style = STYLES[key];
  const label = labelOverride ?? (style ? t(style.labelKey) : status.replace(/_/g, " "));
  const badgeClass = style?.className ?? MUTED;

  return (
    <Badge
      variant="outline"
      className={cn("gap-1.5 rounded-sm px-1.5 py-0.5 text-[11px] font-medium", badgeClass, className)}
    >
      <span aria-hidden="true" className="size-1.5 rounded-[1px] bg-current" />
      {label}
    </Badge>
  );
}
