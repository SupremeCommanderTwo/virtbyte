import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { ensureOk, unwrap } from "../api/errors";
import type { ManagedVm, SnapshotView } from "../api/types";
import { intentKey } from "./management";
import { PROJECT_REFRESH_MS, projectKeys } from "./projects";

const snapshotKeys = {
  list: (projectId: string, vmId: string) => [...projectKeys.scope(projectId), "snapshots", vmId] as const,
};

type SnapshotChange =
  | {
      kind: "create";
      name: string;
      description: string | null;
      live?: boolean;
      includeMemory?: boolean;
      quiesce?: boolean;
    }
  | { kind: "revert"; snapshot: SnapshotView; confirmationName: string }
  | { kind: "delete"; snapshot: SnapshotView };

type Request<K extends SnapshotChange["kind"]> = (
  path: { project_id: string; vm_id: string },
  vm: ManagedVm,
  change: Extract<SnapshotChange, { kind: K }>
) => Promise<{ response: Response; error?: unknown }>;

const REQUESTS: { [K in SnapshotChange["kind"]]: Request<K> } = {
  create: (path, vm, change) =>
    api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/snapshots", {
      params: { path, header: intentKey(vm, `snap:${change.name}`) },
      body: {
        expected_generation: vm.generation,
        name: change.name,
        description: change.description,
        live: change.live ?? false,
        include_memory: change.live ? (change.includeMemory ?? false) : false,
        quiesce: change.quiesce ?? false,
      },
    }),
  revert: (path, vm, change) =>
    api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/snapshots/{snapshot_id}/revert", {
      params: {
        path: { ...path, snapshot_id: change.snapshot.id },
        header: intentKey(vm, `revert:${change.snapshot.id}:${change.confirmationName}`),
      },
      body: { expected_generation: vm.generation, confirmation_name: change.confirmationName },
    }),
  delete: (path, vm, change) =>
    api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/snapshots/{snapshot_id}/delete", {
      params: {
        path: { ...path, snapshot_id: change.snapshot.id },
        header: intentKey(vm, `delete:${change.snapshot.id}`),
      },
      body: { expected_generation: vm.generation },
    }),
};

export function useSnapshots(projectId: string, vmId: string) {
  return useQuery({
    queryKey: snapshotKeys.list(projectId, vmId),
    enabled: Boolean(projectId && vmId),
    refetchInterval: PROJECT_REFRESH_MS,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/vms/{vm_id}/snapshots", {
          params: { path: { project_id: projectId, vm_id: vmId } },
        }),
        "Could not load snapshots"
      ),
  });
}

export function useChangeSnapshot(projectId: string, vm: ManagedVm) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (change: SnapshotChange) => {
      const request = REQUESTS[change.kind] as Request<SnapshotChange["kind"]>;
      const outcome = await request({ project_id: projectId, vm_id: vm.id }, vm, change);
      ensureOk(outcome, `The request was refused (${outcome.response.status})`);
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: projectKeys.scope(projectId) }),
  });
}

export function useDeleteAllSnapshots(projectId: string, vm: ManagedVm) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/snapshots/delete-all", {
          params: {
            path: { project_id: projectId, vm_id: vm.id },
            header: intentKey(vm, "delete-all"),
          },
          body: { expected_generation: vm.generation },
        }),
        "Could not consolidate or delete snapshots"
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: projectKeys.scope(projectId) }),
  });
}
