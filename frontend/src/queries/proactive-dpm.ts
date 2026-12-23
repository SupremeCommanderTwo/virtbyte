import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { unwrap } from "../api/errors";
import type { ProactiveHealthSignalRequest } from "../api/types";

const proactiveDpmKeys = {
  events: (clusterId: string) => ["clusters", clusterId, "resilience", "proactive-events"] as const,
  hosts: (clusterId: string) => ["clusters", clusterId, "resilience", "dpm-hosts"] as const,
  recs: (clusterId: string) => ["clusters", clusterId, "resilience", "dpm-recs"] as const,
};

export function useProactiveHealthEvents(clusterId: string) {
  return useQuery({
    queryKey: proactiveDpmKeys.events(clusterId),
    enabled: Boolean(clusterId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/clusters/{cluster_id}/resilience/proactive-ha/events", {
          params: { path: { cluster_id: clusterId } },
        }),
        "Could not load Proactive HA health events"
      ),
  });
}

export function useReportHealthSignal(clusterId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (body: ProactiveHealthSignalRequest) =>
      unwrap(
        await api.POST("/api/v1/clusters/{cluster_id}/resilience/proactive-ha/signals", {
          params: { path: { cluster_id: clusterId } },
          body,
        }),
        "Could not report Proactive HA signal"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: proactiveDpmKeys.events(clusterId) });
      await client.invalidateQueries({ queryKey: ["nodes"] });
    },
  });
}

export function useDpmHosts(clusterId: string) {
  return useQuery({
    queryKey: proactiveDpmKeys.hosts(clusterId),
    enabled: Boolean(clusterId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/clusters/{cluster_id}/resilience/dpm/hosts", {
          params: { path: { cluster_id: clusterId } },
        }),
        "Could not load DPM host power states"
      ),
  });
}

export function useDpmRecommendations(clusterId: string) {
  return useQuery({
    queryKey: proactiveDpmKeys.recs(clusterId),
    enabled: Boolean(clusterId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/clusters/{cluster_id}/resilience/dpm/recommendations", {
          params: { path: { cluster_id: clusterId } },
        }),
        "Could not load DPM recommendations"
      ),
  });
}

export function useEvaluateDpm(clusterId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/v1/clusters/{cluster_id}/resilience/dpm/evaluate", {
          params: { path: { cluster_id: clusterId } },
        }),
        "Could not evaluate cluster DPM"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: proactiveDpmKeys.recs(clusterId) });
    },
  });
}

export function useApplyDpmRecommendation(clusterId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (recId: string) =>
      unwrap(
        await api.POST("/api/v1/clusters/{cluster_id}/resilience/dpm/recommendations/{rec_id}/apply", {
          params: { path: { cluster_id: clusterId, rec_id: recId } },
        }),
        "Could not apply DPM recommendation"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: proactiveDpmKeys.recs(clusterId) });
      await client.invalidateQueries({ queryKey: proactiveDpmKeys.hosts(clusterId) });
      await client.invalidateQueries({ queryKey: ["nodes"] });
    },
  });
}

export function useDismissDpmRecommendation(clusterId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (recId: string) =>
      unwrap(
        await api.POST("/api/v1/clusters/{cluster_id}/resilience/dpm/recommendations/{rec_id}/dismiss", {
          params: { path: { cluster_id: clusterId, rec_id: recId } },
        }),
        "Could not dismiss DPM recommendation"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: proactiveDpmKeys.recs(clusterId) });
    },
  });
}
