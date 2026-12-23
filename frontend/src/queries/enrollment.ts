import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { unwrap } from "../api/errors";
import type { InvitationPage } from "../api/types";

const PAGE_SIZE = 50;
const REFRESH_MS = 10_000;

export type NodeKind = "local" | "remote";

const enrollmentKeys = {
  list: (clusterId: string) => ["enrollments", clusterId] as const,
  detail: (clusterId: string, enrollmentId: string) => ["enrollments", clusterId, enrollmentId] as const,
};

export function useInfiniteInvitations(clusterId: string) {
  return useInfiniteQuery({
    queryKey: [...enrollmentKeys.list(clusterId), "pages"] as const,
    enabled: Boolean(clusterId),
    refetchInterval: REFRESH_MS,
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page: InvitationPage) => page.next_after ?? undefined,
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/v1/clusters/{cluster_id}/enrollments", {
          params: { path: { cluster_id: clusterId }, query: { limit: PAGE_SIZE, after: pageParam } },
        }),
        "Could not load invitations"
      ),
  });
}

export function useInvitation(clusterId: string, enrollmentId: string) {
  return useQuery({
    queryKey: enrollmentKeys.detail(clusterId, enrollmentId),
    enabled: Boolean(clusterId && enrollmentId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/clusters/{cluster_id}/enrollments/{enrollment_id}", {
          params: { path: { cluster_id: clusterId, enrollment_id: enrollmentId } },
        }),
        "Could not load invitation details"
      ),
  });
}

export function useCreateInvitation(clusterId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ name, kind, agentUrl }: { name: string; kind: NodeKind; agentUrl: string | null }) =>
      unwrap(
        await api.POST("/api/v1/clusters/{cluster_id}/enrollments", {
          params: { path: { cluster_id: clusterId } },
          body: { name, kind, agent_url: agentUrl },
        }),
        "The invitation could not be created",
        {
          409: "Too many unused invitations; revoke some first",
          503: "Enrollment is not configured on this server",
        }
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: enrollmentKeys.list(clusterId) }),
  });
}

export function useRevokeInvitation(clusterId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (enrollmentId: string) =>
      unwrap(
        await api.POST("/api/v1/clusters/{cluster_id}/enrollments/{enrollment_id}/revoke", {
          params: { path: { cluster_id: clusterId, enrollment_id: enrollmentId } },
        }),
        "The invitation could not be revoked",
        { 409: "This invitation can no longer be revoked" }
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: enrollmentKeys.list(clusterId) }),
  });
}
