import { collectPages } from "../api/pagination";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { ensureOk, unwrap } from "../api/errors";
import type { ClusterPage } from "../api/types";

const MAX_CLUSTERS = 100;
const PAGE_SIZE = 50;

const clusterKeys = {
  all: ["clusters"] as const,
  detail: (clusterId: string) => ["clusters", clusterId] as const,
};

export function useClusters({ enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: clusterKeys.all,
    enabled,
    queryFn: ({ signal }) =>
      collectPages(async (after) =>
        unwrap(
          await api.GET("/api/v1/clusters", { signal, params: { query: { limit: MAX_CLUSTERS, after } } }),
          "Could not load clusters"
        )
      ),
  });
}

export function useInfiniteClusters({ enabled = true }: { enabled?: boolean } = {}) {
  return useInfiniteQuery({
    queryKey: [...clusterKeys.all, "pages"] as const,
    enabled,
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page: ClusterPage) => page.next_after ?? undefined,
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/v1/clusters", { params: { query: { limit: PAGE_SIZE, after: pageParam } } }),
        "Could not load clusters"
      ),
  });
}

export function useCluster(clusterId: string) {
  return useQuery({
    queryKey: clusterKeys.detail(clusterId),
    enabled: Boolean(clusterId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/clusters/{cluster_id}", { params: { path: { cluster_id: clusterId } } }),
        "Could not load cluster details"
      ),
  });
}

export function useCreateCluster() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (name: string) => {
      const outcome = await api.POST("/api/v1/clusters", { body: { name } });
      ensureOk(outcome, "The cluster could not be created", { 409: "A cluster with this name exists" });
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: clusterKeys.all }),
  });
}
