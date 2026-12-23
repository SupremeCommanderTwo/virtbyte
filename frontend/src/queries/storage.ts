import { collectPages } from "../api/pagination";
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { unwrap } from "../api/errors";
import type { PoolPage } from "../api/types";

const MAX_ITEMS = 100;
const PAGE_SIZE = 50;

interface PoolFilters {
  clusterId?: string;
  nodeId?: string;
  type?: string;
}

interface NetworkFilters {
  clusterId?: string;
  nodeId?: string;
}

export const storageKeys = {
  pools: ["pools"] as const,
  poolsFiltered: (filters: PoolFilters) => ["pools", "pages", filters] as const,
  networks: ["networks"] as const,
  networksFiltered: (filters: NetworkFilters) => ["networks", "pages", filters] as const,
};

export function usePools({ refetchInterval, enabled = true }: { refetchInterval?: number; enabled?: boolean } = {}) {
  return useQuery({
    queryKey: storageKeys.pools,
    enabled,
    refetchInterval,
    queryFn: ({ signal }) =>
      collectPages(async (after) =>
        unwrap(
          await api.GET("/api/v1/storage/pools", { signal, params: { query: { limit: MAX_ITEMS, after } } }),
          "Could not load storage pools"
        )
      ),
  });
}

export function useInfinitePools(
  filters: PoolFilters,
  { refetchInterval, enabled = true }: { refetchInterval?: number; enabled?: boolean } = {}
) {
  return useInfiniteQuery({
    queryKey: storageKeys.poolsFiltered(filters),
    enabled,
    refetchInterval,
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page: PoolPage) => page.next_after ?? undefined,
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/v1/storage/pools", {
          params: {
            query: {
              cluster_id: filters.clusterId,
              node_id: filters.nodeId,
              type: filters.type,
              limit: PAGE_SIZE,
              after: pageParam,
            },
          },
        }),
        "Could not load storage pools"
      ),
  });
}

export function useNetworks({ enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: storageKeys.networks,
    enabled,
    queryFn: ({ signal }) =>
      collectPages(async (after) =>
        unwrap(
          await api.GET("/api/v1/networks", { signal, params: { query: { limit: MAX_ITEMS, after } } }),
          "Could not load networks"
        )
      ),
  });
}
