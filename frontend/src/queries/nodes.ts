import { collectPages } from "../api/pagination";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { ensureOk, unwrap } from "../api/errors";
import { keyFor } from "../api/idempotency";
import type { NodePage } from "../api/types";

const REFRESH_MS = 10_000;
const MAX_NODES = 100;
const PAGE_SIZE = 50;

const nodeKeys = {
  all: ["nodes"] as const,
  list: (clusterId?: string) => [...nodeKeys.all, "list", clusterId] as const,
  detail: (nodeId: string) => [...nodeKeys.all, "detail", nodeId] as const,
  heldTasks: () => [...nodeKeys.all, "held-tasks"] as const,
};

export function useNodes(clusterId?: string, { enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: nodeKeys.list(clusterId),
    enabled,
    refetchInterval: REFRESH_MS,
    queryFn: ({ signal }) =>
      collectPages(async (after) =>
        unwrap(
          await api.GET("/api/v1/nodes", { signal, params: { query: { cluster_id: clusterId, limit: MAX_NODES, after } } }),
          "Could not load nodes"
        )
      ),
  });
}

export function useInfiniteNodes(clusterId?: string, { enabled = true }: { enabled?: boolean } = {}) {
  return useInfiniteQuery({
    queryKey: [...nodeKeys.list(clusterId), "pages"] as const,
    enabled,
    refetchInterval: REFRESH_MS,
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page: NodePage) => page.next_after ?? undefined,
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/v1/nodes", {
          params: { query: { cluster_id: clusterId, limit: PAGE_SIZE, after: pageParam } },
        }),
        "Could not load nodes"
      ),
  });
}

export function useNode(nodeId: string) {
  return useQuery({
    queryKey: nodeKeys.detail(nodeId),
    enabled: Boolean(nodeId),
    refetchInterval: REFRESH_MS,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/nodes/{node_id}", { params: { path: { node_id: nodeId } } }),
        "Could not load the node"
      ),
  });
}

interface MaintenanceChange {
  enabled: boolean;
  reason: string | null;
  expectedVersion: number;
}

export function useSetMaintenance(nodeId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ enabled, reason, expectedVersion }: MaintenanceChange) => {
      const outcome = await api.POST("/api/v1/nodes/{node_id}/maintenance", {
        params: { path: { node_id: nodeId } },
        body: { enabled, reason, expected_version: expectedVersion },
      });
      ensureOk(outcome, "The change was refused", { 409: "The node changed or was revoked. Review it and try again." });
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: nodeKeys.detail(nodeId) }),
  });
}

interface RegisterNodeInput {
  clusterId: string;
  name: string;
  agentEndpoint: string;
  certificatePem: string | null;
  certificateSha256: string | null;
}

export function useRegisterNode() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ clusterId, name, agentEndpoint, certificatePem, certificateSha256 }: RegisterNodeInput) => {
      const outcome = await api.POST("/api/v1/nodes/register", {
        body: {
          cluster_id: clusterId,
          name,
          agent_endpoint: agentEndpoint,
          certificate_pem: certificatePem,
          certificate_sha256: certificateSha256,
        },
      });
      return unwrap(outcome, "Node registration refused");
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: nodeKeys.all }),
  });
}

interface ReplaceCertificateInput {
  expectedVersion: number;
  certificatePem: string | null;
  certificateSha256: string | null;
}

export function useReplaceNodeCertificate(nodeId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ expectedVersion, certificatePem, certificateSha256 }: ReplaceCertificateInput) => {
      const outcome = await api.POST("/api/v1/nodes/{node_id}/certificate", {
        params: { path: { node_id: nodeId } },
        body: {
          expected_version: expectedVersion,
          certificate_pem: certificatePem,
          certificate_sha256: certificateSha256,
        },
      });
      return unwrap(outcome, "Certificate replacement refused");
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: nodeKeys.all }),
  });
}

export function useHeldTasks({ enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: nodeKeys.heldTasks(),
    enabled,
    refetchInterval: REFRESH_MS,
    queryFn: async () => {
      const page = unwrap(
        await api.GET("/api/v1/nodes/tasks/held", { params: { query: { limit: PAGE_SIZE } } }),
        "Could not load held tasks"
      );
      return page.items;
    },
  });
}

export function useOperatorRetryTask() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ taskId, reason }: { taskId: string; reason: string }) => {
      const outcome = await api.POST("/api/v1/nodes/tasks/{task_id}/retry", {
        params: {
          path: { task_id: taskId },
          header: { "Idempotency-Key": keyFor(`op-retry:${taskId}:${reason}`) },
        },
        body: { reason },
      });
      return unwrap(outcome, "Could not retry held task");
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: nodeKeys.heldTasks() }),
  });
}

export function useFailHeldTask() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ taskId, reason }: { taskId: string; reason: string }) => {
      const outcome = await api.POST("/api/v1/nodes/tasks/{task_id}/fail", {
        params: { path: { task_id: taskId } },
        body: { reason },
      });
      return unwrap(outcome, "Could not retire held task");
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: nodeKeys.heldTasks() }),
  });
}
