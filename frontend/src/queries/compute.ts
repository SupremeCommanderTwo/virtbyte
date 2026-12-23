import { collectPages } from "../api/pagination";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { ensureOk, unwrap } from "../api/errors";
import { keyFor } from "../api/idempotency";
import type {
  ComputeEventPage,
  DiskPage,
  ManagedVm,
  ManagedVmPage,
  Task,
  TaskPage,
  VmItem,
} from "../api/types";
import { PROJECT_REFRESH_MS, projectKeys } from "./projects";

const PAGE_SIZE = 50;
const EVENTS_PAGE_SIZE = 25;
const MAX_DISKS = 100;

export const computeKeys = {
  vms: (projectId: string, includeDeleted = false) =>
    [...projectKeys.scope(projectId), "vms", includeDeleted ? "all" : "active"] as const,
  vm: (projectId: string, vmId: string) => [...projectKeys.scope(projectId), "vm", vmId] as const,
  vmScreenshot: (projectId: string, vmId: string) => [...projectKeys.scope(projectId), "vm", vmId, "screenshot"] as const,
  tasks: (projectId: string) => [...projectKeys.scope(projectId), "tasks"] as const,
  task: (projectId: string, taskId: string) => [...projectKeys.scope(projectId), "task", taskId] as const,
  disks: (projectId: string) => [...projectKeys.scope(projectId), "disks"] as const,
  events: (projectId: string) => [...projectKeys.scope(projectId), "events"] as const,
};

type PowerOperation = "start" | "shutdown" | "reboot";

export function useManagedVms(projectId: string, { includeDeleted = false }: { includeDeleted?: boolean } = {}) {
  return useQuery({
    queryKey: computeKeys.vms(projectId, includeDeleted),
    enabled: Boolean(projectId),
    refetchInterval: PROJECT_REFRESH_MS,
    queryFn: ({ signal }) =>
      collectPages(async (after) =>
        unwrap(
          await api.GET("/api/v1/projects/{project_id}/vms", {
            signal,
            params: {
              path: { project_id: projectId },
              query: { limit: PAGE_SIZE, after, include_deleted: includeDeleted || undefined },
            },
          }),
          "Could not load virtual machines"
        )
      ),
  });
}

export function useInfiniteManagedVms(
  projectId: string,
  { includeDeleted = false }: { includeDeleted?: boolean } = {}
) {
  return useInfiniteQuery({
    queryKey: [...computeKeys.vms(projectId, includeDeleted), "pages"] as const,
    enabled: Boolean(projectId),
    refetchInterval: PROJECT_REFRESH_MS,
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page: ManagedVmPage) => page.next_after ?? undefined,
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/vms", {
          params: {
            path: { project_id: projectId },
            query: { limit: PAGE_SIZE, after: pageParam, include_deleted: includeDeleted || undefined },
          },
        }),
        "Could not load virtual machines"
      ),
  });
}

export function useManagedVm(projectId: string, vmId: string) {
  return useQuery({
    queryKey: computeKeys.vm(projectId, vmId),
    enabled: Boolean(projectId && vmId),
    refetchInterval: PROJECT_REFRESH_MS,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/vms/{vm_id}", {
          params: { path: { project_id: projectId, vm_id: vmId } },
        }),
        "Could not load virtual machine"
      ),
  });
}

export function useVmScreenshot(
  projectId: string,
  vmId: string,
  { enabled = true }: { enabled?: boolean } = {}
) {
  return useQuery({
    queryKey: computeKeys.vmScreenshot(projectId, vmId),
    enabled: Boolean(projectId && vmId && enabled),
    retry: false,
    staleTime: 0,
    queryFn: async () => {
      const outcome = await api.GET("/api/v1/projects/{project_id}/vms/{vm_id}/screenshot", {
        params: { path: { project_id: projectId, vm_id: vmId } },
        parseAs: "blob",
      });
      return unwrap(outcome, "Could not capture VM screenshot") as Blob;
    },
  });
}

export function useTasks(projectId: string) {
  return useQuery({
    queryKey: computeKeys.tasks(projectId),
    enabled: Boolean(projectId),
    refetchInterval: PROJECT_REFRESH_MS,
    queryFn: async () => {
      const page = unwrap(
        await api.GET("/api/v1/projects/{project_id}/tasks", {
          params: { path: { project_id: projectId }, query: { limit: PAGE_SIZE } },
        }),
        "Could not load tasks"
      );
      return page.items;
    },
  });
}

export function useInfiniteTasks(projectId: string) {
  return useInfiniteQuery({
    queryKey: [...computeKeys.tasks(projectId), "pages"] as const,
    enabled: Boolean(projectId),
    refetchInterval: PROJECT_REFRESH_MS,
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page: TaskPage) => page.next_before ?? undefined,
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/tasks", {
          params: { path: { project_id: projectId }, query: { limit: PAGE_SIZE, before: pageParam } },
        }),
        "Could not load tasks"
      ),
  });
}

export function useTask(projectId: string, taskId: string) {
  return useQuery({
    queryKey: computeKeys.task(projectId, taskId),
    enabled: Boolean(projectId && taskId),
    refetchInterval: PROJECT_REFRESH_MS,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/tasks/{task_id}", {
          params: { path: { project_id: projectId, task_id: taskId } },
        }),
        "Could not load task details"
      ),
  });
}

export function useDisks(projectId: string) {
  return useQuery({
    queryKey: computeKeys.disks(projectId),
    enabled: Boolean(projectId),
    refetchInterval: PROJECT_REFRESH_MS,
    queryFn: ({ signal }) =>
      collectPages(async (after) =>
        unwrap(
          await api.GET("/api/v1/projects/{project_id}/disks", {
            signal,
            params: { path: { project_id: projectId }, query: { limit: MAX_DISKS, after } },
          }),
          "Could not load disks"
        )
      ),
  });
}

export function useInfiniteDisks(projectId: string) {
  return useInfiniteQuery({
    queryKey: [...computeKeys.disks(projectId), "pages"] as const,
    enabled: Boolean(projectId),
    refetchInterval: PROJECT_REFRESH_MS,
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page: DiskPage) => page.next_after ?? undefined,
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/disks", {
          params: { path: { project_id: projectId }, query: { limit: PAGE_SIZE, after: pageParam } },
        }),
        "Could not load disks"
      ),
  });
}

export function useDisk(projectId: string, diskId: string) {
  return useQuery({
    queryKey: [...computeKeys.disks(projectId), "detail", diskId] as const,
    enabled: Boolean(projectId && diskId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/disks/{disk_id}", {
          params: { path: { project_id: projectId, disk_id: diskId } },
        }),
        "Could not load disk details"
      ),
  });
}

export function useAttachableDisks(
  projectId: string,
  { search, nodeId, poolId }: { search?: string; nodeId?: string; poolId?: string } = {}
) {
  const q = search?.trim() || undefined;
  return useQuery({
    queryKey: [...computeKeys.disks(projectId), "attachable", q ?? "", nodeId ?? "", poolId ?? ""] as const,
    enabled: Boolean(projectId),
    refetchInterval: PROJECT_REFRESH_MS,
    queryFn: ({ signal }) =>
      collectPages(async (after) =>
        unwrap(
          await api.GET("/api/v1/projects/{project_id}/attachable-disks", {
            signal,
            params: {
              path: { project_id: projectId },
              query: { limit: MAX_DISKS, after, search: q, node_id: nodeId, storage_pool_id: poolId },
            },
          }),
          "Could not load attachable disks"
        )
      ),
  });
}

export function useComputeEvents(projectId: string) {
  return useInfiniteQuery({
    queryKey: computeKeys.events(projectId),
    enabled: Boolean(projectId),
    refetchInterval: PROJECT_REFRESH_MS,
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page: ComputeEventPage) => page.next_before ?? undefined,
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/events", {
          params: { path: { project_id: projectId }, query: { limit: EVENTS_PAGE_SIZE, before: pageParam } },
        }),
        "Could not load activity"
      ),
  });
}

export function useVmAction(projectId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ vm, operation, browserMediaSessionId }: { vm: ManagedVm; operation: PowerOperation; browserMediaSessionId?: string }) => {
      const outcome = await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/actions", {
        params: {
          path: { project_id: projectId, vm_id: vm.id },
          header: { "Idempotency-Key": keyFor(`${vm.id}:${vm.generation}:${operation}${browserMediaSessionId ? ":" + browserMediaSessionId : ""}`) },
        },
        body: { operation, expected_generation: vm.generation, browser_media_session_id: browserMediaSessionId },
      });
      ensureOk(outcome, "The request was refused", { 403: "You are not allowed to do this" });
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: projectKeys.scope(projectId) }),
  });
}

export function useRetryTask(projectId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ task, vm, reason }: { task: Task; vm: ManagedVm; reason: string }) => {
      const outcome = await api.POST("/api/v1/projects/{project_id}/tasks/{task_id}/retry", {
        params: {
          path: { project_id: projectId, task_id: task.id },
          header: { "Idempotency-Key": keyFor(`retry:${task.id}:${vm.generation}:${reason}`) },
        },
        body: { expected_generation: vm.generation, reason },
      });
      ensureOk(outcome, "The request was refused", { 403: "You are not allowed to do this" });
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: projectKeys.scope(projectId) }),
  });
}

export function useReconcileVm(projectId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ vm }: { vm: ManagedVm }) => {
      const outcome = await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/reconcile", {
        params: {
          path: { project_id: projectId, vm_id: vm.id },
          header: { "Idempotency-Key": keyFor(`reconcile:${vm.id}:${vm.generation}:${vm.drift_kind ?? "clean"}`) },
        },
        body: { expected_generation: vm.generation },
      });
      return unwrap(outcome, "Reconciliation was refused");
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: projectKeys.scope(projectId) }),
  });
}

export function useAdoptVm() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      nodeId,
      libvirtUuid,
      projectId,
    }: {
      nodeId: string;
      libvirtUuid: string;
      projectId: string;
    }) => {
      const outcome = await api.POST("/api/v1/projects/{project_id}/vms", {
        params: {
          path: { project_id: projectId },
          header: { "Idempotency-Key": keyFor(`adopt:${projectId}:${nodeId}:${libvirtUuid}`) },
        },
        body: { node_id: nodeId, libvirt_uuid: libvirtUuid },
      });
      return unwrap(outcome, `The adoption was refused (${outcome.response.status})`);
    },
    onSuccess: (_, { projectId }) => queryClient.invalidateQueries({ queryKey: projectKeys.scope(projectId) }),
  });
}

export function useAdoptDiscoveredVm() {
  const adopt = useAdoptVm();
  return {
    ...adopt,
    adoptVm: (vm: VmItem, projectId: string, onSuccess?: () => void) =>
      adopt.mutate({ nodeId: vm.node_id, libvirtUuid: vm.domain_uuid, projectId }, { onSuccess }),
  };
}
