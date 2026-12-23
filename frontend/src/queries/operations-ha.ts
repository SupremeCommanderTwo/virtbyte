import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { ensureOk, unwrap } from "../api/errors";
import { projectKeys } from "./projects";

const opsHaKeys = {
  metrics: (kind: string, id: string) => ["monitoring", "metrics", kind, id] as const,
  alarms: ["monitoring", "alarms"] as const,
  alarmEvents: ["monitoring", "alarm-events"] as const,
  logs: (q: string) => ["monitoring", "logs", q] as const,
  capacity: ["monitoring", "capacity"] as const,
  schedules: (projectId: string) => [...projectKeys.scope(projectId), "schedules"] as const,
  profiles: ["automation", "profiles"] as const,
  tokens: ["automation", "tokens"] as const,
  ha: ["cluster", "ha"] as const,
};

export function useMetricHistory(
  kind: "node" | "vm",
  id: string,
  options: { enabled?: boolean; refetchInterval?: number | false } = {}
) {
  return useQuery({
    queryKey: opsHaKeys.metrics(kind, id),
    enabled: Boolean(id) && (options.enabled ?? true),
    refetchInterval: options.refetchInterval,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/monitoring/metrics/{target_kind}/{target_id}", {
          params: { path: { target_kind: kind, target_id: id } },
        }),
        "Could not load telemetry metrics"
      ),
  });
}

export function useAlarmRules() {
  return useQuery({
    queryKey: opsHaKeys.alarms,
    queryFn: async () => unwrap(await api.GET("/api/v1/monitoring/alarms"), "Could not load alarm rules"),
  });
}

export function useCreateAlarmRule() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: {
      name: string;
      target_kind: "node" | "vm";
      metric: "cpu_percent" | "memory_percent" | "disk_bytes" | "net_bytes";
      operator: "gt" | "gte" | "lt" | "lte";
      threshold: number;
      webhook_url?: string | null;
      webhook_secret?: string | null;
      notify_email?: string | null;
      cooldown_seconds?: number;
    }) =>
      unwrap(
        await api.POST("/api/v1/monitoring/alarms", {
          body: { ...v, enabled: true, cooldown_seconds: v.cooldown_seconds ?? 0 },
        }),
        "Could not create alarm rule"
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: opsHaKeys.alarms }),
  });
}

export function useTestAlarmRule() {
  return useMutation({
    mutationFn: async (ruleId: string) =>
      unwrap(
        await api.POST("/api/v1/monitoring/alarms/{rule_id}/test", {
          params: { path: { rule_id: ruleId } },
        }),
        "Could not test alarm notification"
      ),
  });
}

export function useDeleteAlarmRule() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (ruleId: string) => {
      const outcome = await api.DELETE("/api/v1/monitoring/alarms/{rule_id}", { params: { path: { rule_id: ruleId } } });
      ensureOk(outcome, "Could not delete alarm rule");
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: opsHaKeys.alarms }),
  });
}

export function useAlarmEvents() {
  return useQuery({
    queryKey: opsHaKeys.alarmEvents,
    queryFn: async () => unwrap(await api.GET("/api/v1/monitoring/alarm-events"), "Could not load alarm events"),
  });
}

export function useSearchLogs(query: string, { enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: opsHaKeys.logs(query),
    enabled,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/monitoring/logs", { params: { query: query ? { q: query } : undefined } }),
        "Could not search logs"
      ),
  });
}

export function useCapacityForecast({ enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: opsHaKeys.capacity,
    enabled,
    queryFn: async () => unwrap(await api.GET("/api/v1/monitoring/capacity"), "Could not load capacity forecast"),
  });
}

export function useScheduledTasks(projectId: string) {
  return useQuery({
    queryKey: opsHaKeys.schedules(projectId),
    enabled: Boolean(projectId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/automation/projects/{project_id}/schedules", { params: { path: { project_id: projectId } } }),
        "Could not load schedules"
      ),
  });
}

export function useCreateScheduledTask(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: {
      name: string;
      action: "start" | "shutdown" | "snapshot" | "backup" | "sample_usage";
      cron_expr: string;
      vm_id?: string | null;
      payload?: Record<string, unknown>;
    }) =>
      unwrap(
        await api.POST("/api/v1/automation/projects/{project_id}/schedules", {
          params: { path: { project_id: projectId } },
          body: { ...v, enabled: true },
        }),
        "Could not create schedule"
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: opsHaKeys.schedules(projectId) }),
  });
}

export function useRunScheduledTask(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (scheduleId: string) =>
      unwrap(
        await api.POST("/api/v1/automation/projects/{project_id}/schedules/{schedule_id}/run", {
          params: { path: { project_id: projectId, schedule_id: scheduleId } },
        }),
        "Could not run schedule"
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: opsHaKeys.schedules(projectId) }),
  });
}

export function useDeleteScheduledTask(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (scheduleId: string) => {
      const outcome = await api.DELETE("/api/v1/automation/projects/{project_id}/schedules/{schedule_id}", {
        params: { path: { project_id: projectId, schedule_id: scheduleId } },
      });
      ensureOk(outcome, "Could not delete schedule");
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: opsHaKeys.schedules(projectId) }),
  });
}

export function useResourceProfiles() {
  return useQuery({
    queryKey: opsHaKeys.profiles,
    queryFn: async () => unwrap(await api.GET("/api/v1/automation/profiles"), "Could not load profiles"),
  });
}

export function useCreateResourceProfile() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: { kind: "vm" | "host"; name: string; description: string; spec: Record<string, unknown> }) =>
      unwrap(await api.POST("/api/v1/automation/profiles", { body: v }), "Could not create profile"),
    onSuccess: () => qc.invalidateQueries({ queryKey: opsHaKeys.profiles }),
  });
}

export function useApiTokens({ enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: opsHaKeys.tokens,
    enabled,
    queryFn: async () => unwrap(await api.GET("/api/v1/automation/tokens"), "Could not load API tokens"),
  });
}

export function useCreateApiToken() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: { name: string; platform_admin: boolean; expires_in_days?: number | null }) =>
      unwrap(await api.POST("/api/v1/automation/tokens", { body: v }), "Could not create API token"),
    onSuccess: () => qc.invalidateQueries({ queryKey: opsHaKeys.tokens }),
  });
}

export function useRevokeApiToken() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (tokenId: string) => {
      const outcome = await api.DELETE("/api/v1/automation/tokens/{token_id}", { params: { path: { token_id: tokenId } } });
      ensureOk(outcome, "Could not revoke API token");
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: opsHaKeys.tokens }),
  });
}

export function useHaStatus({ enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: opsHaKeys.ha,
    enabled,
    queryFn: async () => {
      const status = unwrap(await api.GET("/api/v1/cluster/ha"), "Could not load HA cluster status");
      if (
        !status ||
        typeof status.this_backend_id !== "string" ||
        typeof status.multi_replica_ready !== "boolean" ||
        typeof status.cross_replica_console_grants_enabled !== "boolean" ||
        !Array.isArray(status.leases) ||
        !Array.isArray(status.replicas) ||
        status.leases.some((lease) => typeof lease?.leader_id !== "string") ||
        status.replicas.some((replica) => typeof replica?.id !== "string")
      ) {
        throw new Error("Invalid control-plane HA status response");
      }
      return status;
    },
  });
}

export function useStepDownHaRole() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (role: string) =>
      unwrap(await api.POST("/api/v1/cluster/ha/step-down/{role}", { params: { path: { role } } }), "Could not step down leader"),
    onSuccess: () => qc.invalidateQueries({ queryKey: opsHaKeys.ha }),
  });
}
