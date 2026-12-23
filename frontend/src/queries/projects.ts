import { collectPages } from "../api/pagination";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { ensureOk, unwrap } from "../api/errors";
import type { ProjectMemberUpdate, ResourceOwnershipTransfer } from "../api/types";

const MAX_PROJECTS = 200;
export const PROJECT_REFRESH_MS = 5_000;

export const projectKeys = {
  list: ["projects", "list"] as const,
  scope: (projectId: string) => ["projects", projectId] as const,
  detail: (projectId: string) => ["projects", projectId, "detail"] as const,
  usage: (projectId: string) => [...projectKeys.scope(projectId), "usage"] as const,
  members: (projectId: string) => [...projectKeys.scope(projectId), "members"] as const,
};

interface ProjectDraft {
  name: string;
  maxVms: number;
  maxVcpus: number;
  maxMemoryBytes: number;
}

export function useProjects({ enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: projectKeys.list,
    enabled,
    queryFn: ({ signal }) =>
      collectPages(async (after) =>
        unwrap(
          await api.GET("/api/v1/projects", { signal, params: { query: { limit: MAX_PROJECTS, after } } }),
          "Could not load projects"
        )
      ),
  });
}

export function useCreateProject() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (draft: ProjectDraft) =>
      unwrap(
        await api.POST("/api/v1/projects", {
          body: {
            name: draft.name.trim(),
            max_vms: draft.maxVms,
            max_vcpus: draft.maxVcpus,
            max_memory_bytes: draft.maxMemoryBytes,
            max_snapshot_bytes: 100 * 1024 ** 3,
            max_backup_bytes: 200 * 1024 ** 3,
          },
        }),
        "The project could not be created",
        { 403: "Only platform administrators can create projects", 409: "A project with this name exists" }
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: projectKeys.list }),
  });
}

export function useProject(projectId: string) {
  return useQuery({
    queryKey: projectKeys.detail(projectId),
    enabled: Boolean(projectId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}", { params: { path: { project_id: projectId } } }),
        "Could not load project details"
      ),
  });
}

export function useUsage(projectId: string) {
  return useQuery({
    queryKey: projectKeys.usage(projectId),
    enabled: Boolean(projectId),
    refetchInterval: PROJECT_REFRESH_MS,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/usage", { params: { path: { project_id: projectId } } }),
        "Could not load the project"
      ),
  });
}

export function useProjectMembers(projectId: string, { enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: projectKeys.members(projectId),
    enabled: enabled && Boolean(projectId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/members", { params: { path: { project_id: projectId } } }),
        "Could not load project members"
      ),
  });
}

export function useUpdateProjectMember(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ userId, body }: { userId: string; body: ProjectMemberUpdate }) =>
      unwrap(
        await api.PUT("/api/v1/projects/{project_id}/members/{user_id}", {
          params: { path: { project_id: projectId, user_id: userId } },
          body,
        }),
        "Could not update project member"
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: projectKeys.members(projectId) });
      qc.invalidateQueries({ queryKey: ["identity", "users"] });
    },
  });
}

export function useRemoveProjectMember(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (userId: string) => {
      const outcome = await api.DELETE("/api/v1/projects/{project_id}/members/{user_id}", {
        params: { path: { project_id: projectId, user_id: userId } },
      });
      ensureOk(outcome, "Could not remove project member");
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: projectKeys.members(projectId) });
      qc.invalidateQueries({ queryKey: ["identity", "users"] });
    },
  });
}

export function useTransferOwnership(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: ResourceOwnershipTransfer) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/ownership", {
          params: { path: { project_id: projectId } },
          body,
        }),
        "Could not transfer ownership"
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: projectKeys.scope(projectId) });
    },
  });
}
