import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { ensureOk, unwrap } from "../api/errors";
import type { ManagedVm } from "../api/types";
import { intentKey } from "./management";
import { projectKeys } from "./projects";
import { storageKeys } from "./storage";

const storageClusterKeys = {
  all: ["storage-clusters"] as const,
  recommendations: (dcId: string) => ["storage-clusters", dcId, "sdrs"] as const,
  compliance: (projectId?: string) => ["storage-compliance", projectId ?? "global"] as const,
};

export function useDatastoreClusters({ enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: storageClusterKeys.all,
    enabled,
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/storage/datastore-clusters"), "Could not load datastore clusters"),
  });
}

export function useCreateDatastoreCluster() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (body: {
      name: string;
      cluster_id?: string | null;
      description?: string;
      sdrs_enabled?: boolean;
      sdrs_mode?: "manual" | "automated";
      space_utilization_threshold_pct?: number;
      max_imbalance_pct?: number;
      default_policy_id?: string | null;
    }) =>
      unwrap(
        await api.POST("/api/v1/storage/datastore-clusters", {
          body: {
            name: body.name,
            cluster_id: body.cluster_id ?? null,
            description: body.description ?? "",
            sdrs_enabled: body.sdrs_enabled ?? true,
            sdrs_mode: body.sdrs_mode ?? "manual",
            space_utilization_threshold_pct: body.space_utilization_threshold_pct ?? 80,
            max_imbalance_pct: body.max_imbalance_pct ?? 15,
            default_policy_id: body.default_policy_id ?? null,
          },
        }),
        "Could not create datastore cluster"
      ),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: storageClusterKeys.all });
    },
  });
}

export function useDeleteDatastoreCluster() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (dcId: string) => {
      const outcome = await api.DELETE("/api/v1/storage/datastore-clusters/{dc_id}", {
        params: { path: { dc_id: dcId } },
      });
      ensureOk(outcome, "Could not delete datastore cluster");
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: storageClusterKeys.all });
    },
  });
}

export function useUpsertDatastoreMember(dcId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (body: { pool_id: string; maintenance_mode: boolean; weight?: number }) =>
      unwrap(
        await api.PUT("/api/v1/storage/datastore-clusters/{dc_id}/members", {
          params: { path: { dc_id: dcId } },
          body: {
            pool_id: body.pool_id,
            maintenance_mode: body.maintenance_mode,
            weight: body.weight ?? 100,
          },
        }),
        "Could not update datastore cluster member"
      ),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: storageClusterKeys.all });
    },
  });
}

export function useRemoveDatastoreMember(dcId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (poolId: string) => {
      const outcome = await api.DELETE("/api/v1/storage/datastore-clusters/{dc_id}/members/{pool_id}", {
        params: { path: { dc_id: dcId, pool_id: poolId } },
      });
      ensureOk(outcome, "Could not remove pool from datastore cluster");
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: storageClusterKeys.all });
    },
  });
}

export function useCreateStorageAffinityRule(dcId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (body: {
      name: string;
      rule_type: "vmdk_anti_affinity" | "vm_anti_affinity";
      vm_ids: string[];
      enabled?: boolean;
    }) =>
      unwrap(
        await api.POST("/api/v1/storage/datastore-clusters/{dc_id}/affinity-rules", {
          params: { path: { dc_id: dcId } },
          body: {
            name: body.name,
            rule_type: body.rule_type,
            vm_ids: body.vm_ids,
            enabled: body.enabled ?? true,
          },
        }),
        "Could not create storage affinity rule"
      ),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: storageClusterKeys.all });
    },
  });
}

export function useDeleteStorageAffinityRule(dcId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (ruleId: string) => {
      const outcome = await api.DELETE("/api/v1/storage/datastore-clusters/{dc_id}/affinity-rules/{rule_id}", {
        params: { path: { dc_id: dcId, rule_id: ruleId } },
      });
      ensureOk(outcome, "Could not delete storage affinity rule");
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: storageClusterKeys.all });
    },
  });
}

export function useSdrsRecommendations(dcId: string, { enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: storageClusterKeys.recommendations(dcId),
    enabled: enabled && Boolean(dcId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/storage/datastore-clusters/{dc_id}/sdrs/recommendations", {
          params: { path: { dc_id: dcId } },
        }),
        "Could not load SDRS recommendations"
      ),
  });
}

export function useEvaluateSdrs(dcId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/v1/storage/datastore-clusters/{dc_id}/sdrs/evaluate", {
          params: { path: { dc_id: dcId } },
        }),
        "Could not evaluate SDRS"
      ),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: storageClusterKeys.all });
      queryClient.invalidateQueries({ queryKey: storageClusterKeys.recommendations(dcId) });
    },
  });
}

export function useApplySdrsRecommendation(dcId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (recId: string) =>
      unwrap(
        await api.POST("/api/v1/storage/datastore-clusters/{dc_id}/sdrs/recommendations/{rec_id}/apply", {
          params: { path: { dc_id: dcId, rec_id: recId } },
        }),
        "Could not apply SDRS recommendation"
      ),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: storageClusterKeys.all });
      queryClient.invalidateQueries({ queryKey: storageClusterKeys.recommendations(dcId) });
      queryClient.invalidateQueries({ queryKey: storageKeys.pools });
    },
  });
}

export function useDismissSdrsRecommendation(dcId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (recId: string) =>
      unwrap(
        await api.POST("/api/v1/storage/datastore-clusters/{dc_id}/sdrs/recommendations/{rec_id}/dismiss", {
          params: { path: { dc_id: dcId, rec_id: recId } },
        }),
        "Could not dismiss SDRS recommendation"
      ),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: storageClusterKeys.all });
      queryClient.invalidateQueries({ queryKey: storageClusterKeys.recommendations(dcId) });
    },
  });
}

export function useApplyAllSdrsRecommendations(dcId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/v1/storage/datastore-clusters/{dc_id}/sdrs/apply-all", {
          params: { path: { dc_id: dcId } },
        }),
        "Could not apply pending SDRS recommendations"
      ),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: storageClusterKeys.all });
      queryClient.invalidateQueries({ queryKey: storageClusterKeys.recommendations(dcId) });
      queryClient.invalidateQueries({ queryKey: storageKeys.pools });
    },
  });
}

export function useStorageCompliance(projectId?: string, { enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: storageClusterKeys.compliance(projectId),
    enabled,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/storage/policies/compliance", {
          params: { query: projectId ? { project_id: projectId } : undefined },
        }),
        "Could not load storage policy compliance"
      ),
  });
}

export function useDiscoverStorageSources() {
  return useMutation({
    mutationFn: async (body: {
      node_id: string;
      pool_type: "dir" | "netfs" | "iscsi" | "logical";
      source_host?: string | null;
      source_port?: number | null;
    }) =>
      unwrap(
        await api.POST("/api/v1/storage/sources/discover", {
          body: {
            node_id: body.node_id,
            pool_type: body.pool_type,
            source_host: body.source_host ?? null,
            source_port: body.source_port ?? null,
          },
        }),
        "Could not probe host sources"
      ),
  });
}

export function useLiveMoveDisk(projectId: string, vm: ManagedVm) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ diskId, targetPoolId }: { diskId: string; targetPoolId: string }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/disks/{disk_id}/live-move", {
          params: {
            path: { project_id: projectId, vm_id: vm.id, disk_id: diskId },
            header: intentKey(vm, `disk-live-move:${diskId}:${targetPoolId}`),
          },
          body: { target_pool_id: targetPoolId, expected_generation: vm.generation },
        }),
        "Could not start live Storage vMotion"
      ),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: projectKeys.scope(projectId) });
    },
  });
}

export function useUpdateDiskQos(projectId: string, vmId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      diskId,
      storage_policy_id,
      read_iops_sec,
      write_iops_sec,
      read_bytes_sec,
      write_bytes_sec,
      thin_provisioned,
    }: {
      diskId: string;
      storage_policy_id?: string | null;
      read_iops_sec?: number | null;
      write_iops_sec?: number | null;
      read_bytes_sec?: number | null;
      write_bytes_sec?: number | null;
      thin_provisioned?: boolean;
    }) =>
      unwrap(
        await api.PUT("/api/v1/projects/{project_id}/vms/{vm_id}/disks/{disk_id}/qos", {
          params: { path: { project_id: projectId, vm_id: vmId, disk_id: diskId } },
          body: { storage_policy_id, read_iops_sec, write_iops_sec, read_bytes_sec, write_bytes_sec, thin_provisioned },
        }),
        "Could not update disk QoS settings"
      ),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: projectKeys.scope(projectId) });
      queryClient.invalidateQueries({ queryKey: storageClusterKeys.compliance(projectId) });
    },
  });
}

export function useReclaimDiskSpace(projectId: string, vmId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      diskId,
      mount_point,
      minimum_bytes = 0,
    }: {
      diskId: string;
      mount_point?: string | null;
      minimum_bytes?: number;
    }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/disks/{disk_id}/reclaim", {
          params: { path: { project_id: projectId, vm_id: vmId, disk_id: diskId } },
          body: { mount_point: mount_point ?? null, minimum_bytes },
        }),
        "Could not reclaim filesystem space"
      ),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: storageKeys.pools });
    },
  });
}
