import { useMutation, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { ensureOk } from "../api/errors";
import { keyFor } from "../api/idempotency";
import type { DiskView, HardwareProfile, ManagedVm } from "../api/types";
import { projectKeys } from "./projects";

export type DiskFate = "retain" | "delete_owned";

type Management =
  | { kind: "rename"; displayName: string }
  | { kind: "configure"; vcpus: number; memoryMib: number; hardware: HardwareProfile; attachedDiskIds?: string[] }
  | { kind: "force-stop"; reason: string }
  | { kind: "force-reboot"; reason: string }
  | { kind: "delete"; confirmationName: string; disks: DiskFate };

type Request<K extends Management["kind"]> = (
  projectId: string,
  vm: ManagedVm,
  change: Extract<Management, { kind: K }>
) => Promise<{ response: Response; error?: unknown }>;

const REQUESTS: { [K in Management["kind"]]: Request<K> } = {
  rename: (projectId, vm, change) =>
    api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/rename", {
      params: { path: { project_id: projectId, vm_id: vm.id } },
      body: { expected_generation: vm.generation, display_name: change.displayName },
    }),
  configure: (projectId, vm, change) => {
    const size = { vcpus: change.vcpus, memory: change.memoryMib };
    return api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/configure", {
      params: {
        path: { project_id: projectId, vm_id: vm.id },
        header: intentKey(vm, JSON.stringify([size, change.hardware, change.attachedDiskIds ?? null])),
      },
      body: {
        expected_generation: vm.generation,
        vcpus: change.vcpus,
        memory_mib: change.memoryMib,
        hardware: change.hardware,
        ...(change.attachedDiskIds !== undefined ? { attached_disk_ids: change.attachedDiskIds } : {}),
      },
    });
  },
  "force-stop": (projectId, vm, change) =>
    api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/force-stop", {
      params: { path: { project_id: projectId, vm_id: vm.id }, header: intentKey(vm, `stop:${change.reason}`) },
      body: { expected_generation: vm.generation, reason: change.reason },
    }),
  "force-reboot": (projectId, vm, change) =>
    api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/force-reboot", {
      params: { path: { project_id: projectId, vm_id: vm.id }, header: intentKey(vm, `force-reboot:${change.reason}`) },
      body: { expected_generation: vm.generation, reason: change.reason },
    }),
  delete: (projectId, vm, change) =>
    api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/delete", {
      params: {
        path: { project_id: projectId, vm_id: vm.id },
        header: intentKey(vm, `delete:${change.disks}:${change.confirmationName}`),
      },
      body: { expected_generation: vm.generation, confirmation_name: change.confirmationName, disks: change.disks },
    }),
};

export function useManageVm(projectId: string, vm: ManagedVm) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (change: Management) => {
      const request = REQUESTS[change.kind] as Request<Management["kind"]>;
      const outcome = await request(projectId, vm, change);
      ensureOk(outcome, `The request was refused (${outcome.response.status})`);
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: projectKeys.scope(projectId) }),
  });
}

export function useCleanupRetainedDisks(projectId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ disk, confirmationName }: { disk: DiskView; confirmationName: string }) => {
      const outcome = await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/retained-disks/cleanup", {
        params: {
          path: { project_id: projectId, vm_id: disk.vm_id },
          header: { "Idempotency-Key": keyFor(`cleanup:${disk.vm_id}:${disk.vm_generation}:${confirmationName}`) },
        },
        body: { expected_generation: disk.vm_generation, confirmation_name: confirmationName },
      });
      ensureOk(outcome, "The request was refused", { 403: "You are not allowed to do this" });
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: projectKeys.scope(projectId) }),
  });
}

export function intentKey(vm: ManagedVm, intent: string) {
  return { "Idempotency-Key": keyFor(`${vm.id}:${vm.generation}:${intent}`) };
}
