import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { unwrap } from "../api/errors";
import type { HostComplianceProfileUpdate, HostRemediationRequest } from "../api/types";

const complianceKeys = {
  profile: (clusterId: string) => ["clusters", clusterId, "compliance", "profile"] as const,
  scan: (clusterId: string) => ["clusters", clusterId, "compliance", "scan"] as const,
  remediations: (clusterId: string) => ["clusters", clusterId, "compliance", "remediations"] as const,
};

export function useHostComplianceProfile(clusterId: string) {
  return useQuery({
    queryKey: complianceKeys.profile(clusterId),
    enabled: Boolean(clusterId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/clusters/{cluster_id}/compliance/profile", {
          params: { path: { cluster_id: clusterId } },
        }),
        "Could not load host compliance profile"
      ),
  });
}

export function useUpdateHostComplianceProfile(clusterId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (body: HostComplianceProfileUpdate) =>
      unwrap(
        await api.PUT("/api/v1/clusters/{cluster_id}/compliance/profile", {
          params: { path: { cluster_id: clusterId } },
          body,
        }),
        "Could not update compliance profile"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: complianceKeys.profile(clusterId) });
      await client.invalidateQueries({ queryKey: complianceKeys.scan(clusterId) });
    },
  });
}

export function useClusterComplianceScan(clusterId: string) {
  return useQuery({
    queryKey: complianceKeys.scan(clusterId),
    enabled: Boolean(clusterId),
    queryFn: async () =>
      unwrap(
        await api.POST("/api/v1/clusters/{cluster_id}/compliance/scan", {
          params: { path: { cluster_id: clusterId } },
        }),
        "Could not scan cluster compliance"
      ),
  });
}

export function useRemediationRuns(clusterId: string) {
  return useQuery({
    queryKey: complianceKeys.remediations(clusterId),
    enabled: Boolean(clusterId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/clusters/{cluster_id}/compliance/remediations", {
          params: { path: { cluster_id: clusterId } },
        }),
        "Could not load remediation history"
      ),
  });
}

export function useRemediateCluster(clusterId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (body: HostRemediationRequest) =>
      unwrap(
        await api.POST("/api/v1/clusters/{cluster_id}/compliance/remediate", {
          params: { path: { cluster_id: clusterId } },
          body,
        }),
        "Could not run cluster rolling remediation"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: complianceKeys.scan(clusterId) });
      await client.invalidateQueries({ queryKey: complianceKeys.remediations(clusterId) });
      await client.invalidateQueries({ queryKey: ["nodes"] });
    },
  });
}
