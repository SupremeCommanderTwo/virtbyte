"use client";

import * as React from "react";
import { Activity, RefreshCw } from "lucide-react";
import { Area, AreaChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { Button } from "@/components/ui/button";
import { useMetricHistory } from "@/queries/operations-ha";
import { useI18n } from "./i18n-provider";

const LIVE_POLL_MS = 10_000;

export function VmTelemetryCard({ vmId }: { vmId: string }) {
  const { t, locale, formatBytes } = useI18n();
  const query = useMetricHistory("vm", vmId, { enabled: Boolean(vmId), refetchInterval: LIVE_POLL_MS });
  const samples = query.data ?? [];
  const latest = samples.length > 0 ? samples[samples.length - 1] : null;

  const chartData = React.useMemo(
    () =>
      samples.slice(-30).map((pt) => ({
        time: new Date(pt.sampled_at_unix_ms).toLocaleTimeString(locale),
        cpu: Number(pt.cpu_percent.toFixed(1)),
        memory: pt.memory_total_bytes > 0 ? Number(((pt.memory_used_bytes / pt.memory_total_bytes) * 100).toFixed(1)) : 0,
      })),
    [samples, locale]
  );

  return (
    <div className="space-y-3 rounded-lg border bg-muted/20 p-3">
      <div className="flex items-center justify-between gap-2">
        <span className="flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
          <Activity className="size-3.5 text-primary" aria-hidden="true" />
          {t("opsSecurity.monitoring.telemetryTitle")}
        </span>
        <Button type="button" size="sm" variant="ghost" className="h-7 px-2 text-xs" onClick={() => void query.refetch()}>
          <RefreshCw className={query.isFetching ? "size-3 animate-spin" : "size-3"} aria-hidden="true" />
        </Button>
      </div>

      {latest ? (
        <div className="grid grid-cols-2 gap-2 text-xs sm:grid-cols-4">
          <div className="rounded border bg-background px-2.5 py-1.5">
            <div className="text-[11px] text-muted-foreground">{t("opsSecurity.monitoring.latestCpu")}</div>
            <div className="font-semibold">{latest.cpu_percent.toFixed(1)}%</div>
          </div>
          <div className="rounded border bg-background px-2.5 py-1.5">
            <div className="text-[11px] text-muted-foreground">{t("opsSecurity.monitoring.memoryUsed")}</div>
            <div className="font-semibold">{formatBytes(latest.memory_used_bytes)}</div>
          </div>
          <div className="rounded border bg-background px-2.5 py-1.5">
            <div className="text-[11px] text-muted-foreground">{t("opsSecurity.monitoring.diskIoRw")}</div>
            <div className="font-semibold">
              {formatBytes(latest.disk_read_bytes)} / {formatBytes(latest.disk_write_bytes)}
            </div>
          </div>
          <div className="rounded border bg-background px-2.5 py-1.5">
            <div className="text-[11px] text-muted-foreground">{t("opsSecurity.monitoring.networkIoRxTx")}</div>
            <div className="font-semibold">
              {formatBytes(latest.net_rx_bytes)} / {formatBytes(latest.net_tx_bytes)}
            </div>
          </div>
        </div>
      ) : null}

      {chartData.length === 0 ? (
        <p className="py-4 text-center text-xs text-muted-foreground">{t("opsSecurity.monitoring.noSamplesVm")}</p>
      ) : (
        <div className="h-36 w-full">
          <ResponsiveContainer width="100%" height="100%">
            <AreaChart data={chartData}>
              <CartesianGrid strokeDasharray="3 3" />
              <XAxis dataKey="time" hide />
              <YAxis domain={[0, 100]} width={30} tick={{ fontSize: 10 }} />
              <Tooltip />
              <Area
                type="monotone"
                dataKey="cpu"
                name={t("opsSecurity.monitoring.cpuSeriesName")}
                stroke="hsl(var(--primary))"
                fill="hsl(var(--primary) / 0.2)"
              />
              <Area
                type="monotone"
                dataKey="memory"
                name={t("opsSecurity.monitoring.memorySeriesName")}
                stroke="#10b981"
                fill="#10b98133"
              />
            </AreaChart>
          </ResponsiveContainer>
        </div>
      )}
    </div>
  );
}
