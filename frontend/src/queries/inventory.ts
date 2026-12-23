import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import { unwrap } from "../api/errors";
import type { EventKind, EventPage, VmPage, VmState } from "../api/types";

const REFRESH_MS = 10_000;
const PAGE_SIZE = 50;

interface VmFilters {
  clusterId?: string;
  nodeId?: string;
  state?: VmState;
  search?: string;
}

interface EventFilters {
  clusterId?: string;
  kind?: EventKind;
  nodeId?: string;
}

const inventoryKeys = {
  vms: (filters: VmFilters) => ["inventory", "vms", filters] as const,
  vm: (vmId: string) => ["inventory", "vm", vmId] as const,
  events: (filters: EventFilters) => ["inventory", "events", filters] as const,
};

export function useInventoryVms(filters: VmFilters, { enabled = true }: { enabled?: boolean } = {}) {
  return useInfiniteQuery({
    queryKey: inventoryKeys.vms(filters),
    enabled,
    refetchInterval: REFRESH_MS,
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page: VmPage) => page.next_after ?? undefined,
    queryFn: async ({ pageParam }) => {
      const query = {
        cluster_id: filters.clusterId,
        node_id: filters.nodeId,
        state: filters.state,
        q: filters.search,
        limit: PAGE_SIZE,
        after: pageParam,
      };
      return unwrap(await api.GET("/api/v1/vms", { params: { query } }), "Could not load virtual machines");
    },
  });
}

export function useInventoryVm(vmId: string) {
  return useQuery({
    queryKey: inventoryKeys.vm(vmId),
    enabled: Boolean(vmId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/vms/{vm_id}", { params: { path: { vm_id: vmId } } }),
        "Could not load discovered virtual machine"
      ),
  });
}

export function useEvents(filters: EventFilters, { enabled = true }: { enabled?: boolean } = {}) {
  return useInfiniteQuery({
    queryKey: inventoryKeys.events(filters),
    enabled,
    refetchInterval: REFRESH_MS,
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page: EventPage) => page.next_before ?? undefined,
    queryFn: async ({ pageParam }) => {
      const query = {
        cluster_id: filters.clusterId,
        kind: filters.kind,
        node_id: filters.nodeId,
        limit: PAGE_SIZE,
        before: pageParam,
      };
      return unwrap(await api.GET("/api/v1/events", { params: { query } }), "Could not load events");
    },
  });
}
