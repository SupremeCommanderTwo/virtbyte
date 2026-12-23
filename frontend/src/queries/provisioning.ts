import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { ensureOk, unwrap } from "../api/errors";
import { keyFor } from "../api/idempotency";
import type { CandidatePair, PlacementPreflightRequest, ProvisionRequest } from "../api/types";
import { projectKeys } from "./projects";

export const MAX_CANDIDATES = 16;
const CAPACITY_REFRESH_MS = 10_000;

export type VmSpec = Omit<ProvisionRequest, "storage_pool_id" | "network_id">;

interface Placement {
  key: string;
  pool: string;
  network: string;
}

export type Destination =
  | { automatic: false; pair: Placement | undefined }
  | { automatic: true; candidates: Placement[] };

export function usePlacementCapacity(projectId: string, { enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: [...projectKeys.scope(projectId), "placement-capacity"] as const,
    enabled: enabled && Boolean(projectId),
    refetchInterval: CAPACITY_REFRESH_MS,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/placement/capacity", {
          params: { path: { project_id: projectId } },
        }),
        "Could not load placement capacity"
      ),
  });
}

export function usePlacementPreflight(
  projectId: string,
  request: PlacementPreflightRequest,
  { enabled = true }: { enabled?: boolean } = {}
) {
  const serialized = JSON.stringify(request);
  return useQuery({
    queryKey: [...projectKeys.scope(projectId), "placement-preflight", serialized] as const,
    enabled: enabled && Boolean(projectId) && Boolean(request.name),
    staleTime: 3_000,
    queryFn: async () =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/placement/preflight", {
          params: { path: { project_id: projectId } },
          body: request,
        }),
        "Could not evaluate placement"
      ),
  });
}

export function useCreateVm(projectId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ spec, destination }: { spec: VmSpec; destination: Destination }) => {
      const path = { project_id: projectId };
      const pair = destination.automatic ? "" : (destination.pair?.key ?? "");
      const intent = JSON.stringify({ common: spec, automatic: destination.automatic, pair });
      const header = { "Idempotency-Key": keyFor(`vm:${projectId}:${intent}`) };

      const outcome = destination.automatic
        ? await api.POST("/api/v1/projects/{project_id}/schedule", {
            params: { path, header },
            body: { ...spec, candidates: destination.candidates.slice(0, MAX_CANDIDATES).map(candidate) },
          })
        : await api.POST("/api/v1/projects/{project_id}/provision", {
            params: { path, header },
            body: {
              ...spec,
              storage_pool_id: destination.pair?.pool ?? "",
              network_id: destination.pair?.network ?? "",
            },
          });
      ensureOk(outcome, `The request was refused (${outcome.response.status})`);
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: projectKeys.scope(projectId) }),
  });
}

function candidate(placement: Placement): CandidatePair {
  return { storage_pool_id: placement.pool, network_id: placement.network };
}
