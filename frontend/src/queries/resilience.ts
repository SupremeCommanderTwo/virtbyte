import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { unwrap } from "../api/errors";
import type {
  AffinityRuleView,
  ClusterResiliencePolicyUpdate,
  ClusterResiliencePolicyView,
  DrsEvaluateResult,
  DrsRecommendationView,
  FaultTolerancePairView,
  HaFailoverEventView,
  MigrationOperationView,
  ResourcePoolView,
} from "../api/types";
import { projectKeys } from "./projects";

const resilienceKeys = {
  migrations: (projectId: string, vmId: string) => [...projectKeys.scope(projectId), "migrations", vmId] as const,
  ft: (projectId: string, vmId: string) => [...projectKeys.scope(projectId), "ft", vmId] as const,
  policy: (clusterId: string) => ["clusters", clusterId, "resilience", "policy"] as const,
  pools: (clusterId: string) => ["clusters", clusterId, "resilience", "pools"] as const,
  rules: (clusterId: string) => ["clusters", clusterId, "resilience", "rules"] as const,
  haEvents: (clusterId: string) => ["clusters", clusterId, "resilience", "ha-events"] as const,
  drsRecs: (clusterId: string) => ["clusters", clusterId, "resilience", "drs-recs"] as const,
};

export function useVmMigrations(projectId: string, vmId: string) {
  return useQuery<MigrationOperationView[]>({
    queryKey: resilienceKeys.migrations(projectId, vmId),
    enabled: Boolean(projectId && vmId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/vms/{vm_id}/migrations", {
          params: { path: { project_id: projectId, vm_id: vmId } },
        }),
        "Could not load VM migrations"
      ),
  });
}

export function useLiveMigrateVm(projectId: string, vmId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: {
      targetNodeId: string;
      expectedGeneration: number;
      bandwidthMbps?: number;
      maxDowntimeMs?: number;
      postCopy?: boolean;
      autoConverge?: boolean;
      encrypted?: boolean;
      requireSharedStorage?: boolean;
      dryRun?: boolean;
    }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/migrate/live", {
          params: {
            path: { project_id: projectId, vm_id: vmId },
            header: { "Idempotency-Key": `migrate:${vmId}:${v.expectedGeneration}:${Date.now()}` },
          },
          body: {
            target_node_id: v.targetNodeId,
            expected_generation: v.expectedGeneration,
            bandwidth_mbps: v.bandwidthMbps ?? 0,
            max_downtime_ms: v.maxDowntimeMs ?? 300,
            post_copy: v.postCopy ?? false,
            auto_converge: v.autoConverge ?? true,
            encrypted: v.encrypted ?? true,
            require_shared_storage: v.requireSharedStorage ?? true,
            dry_run: v.dryRun ?? false,
          },
        }),
        "Could not start live migration"
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: projectKeys.scope(projectId) }),
  });
}

export function useFaultTolerance(projectId: string, vmId: string) {
  return useQuery<FaultTolerancePairView | null>({
    queryKey: resilienceKeys.ft(projectId, vmId),
    enabled: Boolean(projectId && vmId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/vms/{vm_id}/fault-tolerance", {
          params: { path: { project_id: projectId, vm_id: vmId } },
        }),
        "Could not load Fault Tolerance status"
      ),
  });
}

export function useEnableFaultTolerance(projectId: string, vmId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: {
      secondaryNodeId: string;
      expectedGeneration: number;
      checkpointIntervalMs?: number;
      replicationPort?: number;
    }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/fault-tolerance", {
          params: {
            path: { project_id: projectId, vm_id: vmId },
            header: { "Idempotency-Key": `ft-on:${vmId}:${v.expectedGeneration}:${Date.now()}` },
          },
          body: {
            secondary_node_id: v.secondaryNodeId,
            expected_generation: v.expectedGeneration,
            checkpoint_interval_ms: v.checkpointIntervalMs ?? 250,
            replication_port: v.replicationPort ?? 9000,
            experimental_colo: true,
          },
        }),
        "Could not enable Fault Tolerance"
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: projectKeys.scope(projectId) }),
  });
}

export function useFailoverFaultTolerance(projectId: string, vmId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (expectedGeneration: number) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/fault-tolerance/failover", {
          params: {
            path: { project_id: projectId, vm_id: vmId },
            header: { "Idempotency-Key": `ft-fail:${vmId}:${expectedGeneration}:${Date.now()}` },
          },
          body: { expected_generation: expectedGeneration },
        }),
        "Could not fail over Fault Tolerance secondary"
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: projectKeys.scope(projectId) }),
  });
}

export function useDisableFaultTolerance(projectId: string, vmId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async () =>
      unwrap(
        await api.DELETE("/api/v1/projects/{project_id}/vms/{vm_id}/fault-tolerance", {
          params: {
            path: { project_id: projectId, vm_id: vmId },
            header: { "Idempotency-Key": `ft-off:${vmId}:${Date.now()}` },
          },
        }),
        "Could not disable Fault Tolerance"
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: projectKeys.scope(projectId) }),
  });
}

export function useClusterResiliencePolicy(clusterId: string) {
  return useQuery<ClusterResiliencePolicyView>({
    queryKey: resilienceKeys.policy(clusterId),
    enabled: Boolean(clusterId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/clusters/{cluster_id}/resilience/policy", {
          params: { path: { cluster_id: clusterId } },
        }),
        "Could not load HA/DRS policy"
      ),
  });
}

export function useUpdateClusterResiliencePolicy(clusterId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: ClusterResiliencePolicyUpdate) =>
      unwrap(
        await api.PUT("/api/v1/clusters/{cluster_id}/resilience/policy", {
          params: { path: { cluster_id: clusterId } },
          body,
        }),
        "Could not update HA/DRS policy"
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: resilienceKeys.policy(clusterId) }),
  });
}

export function useResourcePools(clusterId: string) {
  return useQuery<ResourcePoolView[]>({
    queryKey: resilienceKeys.pools(clusterId),
    enabled: Boolean(clusterId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/clusters/{cluster_id}/resilience/resource-pools", {
          params: { path: { cluster_id: clusterId } },
        }),
        "Could not load resource pools"
      ),
  });
}

export function useCreateResourcePool(clusterId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: { name: string; cpuShares: number; memoryShares: number }) =>
      unwrap(
        await api.POST("/api/v1/clusters/{cluster_id}/resilience/resource-pools", {
          params: { path: { cluster_id: clusterId } },
          body: {
            name: v.name,
            project_id: null,
            cpu_shares: v.cpuShares,
            cpu_reservation_cores: 0,
            cpu_limit_cores: null,
            memory_shares: v.memoryShares,
            memory_reservation_mb: 0,
            memory_limit_mb: null,
          },
        }),
        "Could not create resource pool"
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: resilienceKeys.pools(clusterId) }),
  });
}

export function useDeleteResourcePool(clusterId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (poolId: string) => {
      const res = await api.DELETE("/api/v1/clusters/{cluster_id}/resilience/resource-pools/{pool_id}", {
        params: { path: { cluster_id: clusterId, pool_id: poolId } },
      });
      if (res.error) throw new Error("Could not delete resource pool");
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: resilienceKeys.pools(clusterId) }),
  });
}

export function useAffinityRules(clusterId: string) {
  return useQuery<AffinityRuleView[]>({
    queryKey: resilienceKeys.rules(clusterId),
    enabled: Boolean(clusterId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/clusters/{cluster_id}/resilience/affinity-rules", {
          params: { path: { cluster_id: clusterId } },
        }),
        "Could not load affinity rules"
      ),
  });
}

export function useCreateAffinityRule(clusterId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: {
      name: string;
      ruleType: "vm_affinity" | "vm_anti_affinity" | "vm_to_host_should" | "vm_to_host_must";
      vmIds: string[];
      nodeIds: string[];
    }) =>
      unwrap(
        await api.POST("/api/v1/clusters/{cluster_id}/resilience/affinity-rules", {
          params: { path: { cluster_id: clusterId } },
          body: {
            name: v.name,
            rule_type: v.ruleType,
            enabled: true,
            vm_ids: v.vmIds,
            node_ids: v.nodeIds,
          },
        }),
        "Could not create affinity rule"
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: resilienceKeys.rules(clusterId) }),
  });
}

export function useDeleteAffinityRule(clusterId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (ruleId: string) => {
      const res = await api.DELETE("/api/v1/clusters/{cluster_id}/resilience/affinity-rules/{rule_id}", {
        params: { path: { cluster_id: clusterId, rule_id: ruleId } },
      });
      if (res.error) throw new Error("Could not delete affinity rule");
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: resilienceKeys.rules(clusterId) }),
  });
}

export function useHaFailoverEvents(clusterId: string) {
  return useQuery<HaFailoverEventView[]>({
    queryKey: resilienceKeys.haEvents(clusterId),
    enabled: Boolean(clusterId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/clusters/{cluster_id}/resilience/ha/events", {
          params: { path: { cluster_id: clusterId } },
        }),
        "Could not load HA events"
      ),
  });
}

export function useTriggerHaFailover(clusterId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: { failedNodeId: string; reason: string; dryRun: boolean }) =>
      unwrap(
        await api.POST("/api/v1/clusters/{cluster_id}/resilience/ha/failover", {
          params: { path: { cluster_id: clusterId } },
          body: { failed_node_id: v.failedNodeId, reason: v.reason, dry_run: v.dryRun },
        }),
        "HA failover execution failed"
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: resilienceKeys.haEvents(clusterId) }),
  });
}

export function useDrsRecommendations(clusterId: string) {
  return useQuery<DrsRecommendationView[]>({
    queryKey: resilienceKeys.drsRecs(clusterId),
    enabled: Boolean(clusterId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/clusters/{cluster_id}/resilience/drs/recommendations", {
          params: { path: { cluster_id: clusterId } },
        }),
        "Could not load DRS recommendations"
      ),
  });
}

export function useEvaluateDrs(clusterId: string) {
  const qc = useQueryClient();
  return useMutation<DrsEvaluateResult>({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/v1/clusters/{cluster_id}/resilience/drs/evaluate", {
          params: { path: { cluster_id: clusterId } },
        }),
        "DRS evaluation failed"
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: resilienceKeys.drsRecs(clusterId) }),
  });
}

export function useApplyDrsRecommendation(clusterId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (recId: string) =>
      unwrap(
        await api.POST("/api/v1/clusters/{cluster_id}/resilience/drs/recommendations/{rec_id}/apply", {
          params: { path: { cluster_id: clusterId, rec_id: recId }, header: { "Idempotency-Key": `drs-apply:${recId}:${Date.now()}` } },
        }),
        "Could not apply DRS recommendation"
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: resilienceKeys.drsRecs(clusterId) }),
  });
}

export function useDismissDrsRecommendation(clusterId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (recId: string) =>
      unwrap(
        await api.POST("/api/v1/clusters/{cluster_id}/resilience/drs/recommendations/{rec_id}/dismiss", {
          params: { path: { cluster_id: clusterId, rec_id: recId } },
        }),
        "Could not dismiss DRS recommendation"
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: resilienceKeys.drsRecs(clusterId) }),
  });
}

export function useApplyAllDrsRecommendations(clusterId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/v1/clusters/{cluster_id}/resilience/drs/apply-all", {
          params: {
            path: { cluster_id: clusterId },
            header: { "Idempotency-Key": `drs-apply-all:${clusterId}:${Date.now()}` },
          },
        }),
        "Could not apply DRS recommendations"
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: resilienceKeys.drsRecs(clusterId) }),
  });
}
