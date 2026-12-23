import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { ensureOk, unwrap } from "../api/errors";
import type { UserQuotaUpsertRequest } from "../api/types";
import { projectKeys } from "./projects";

const userQuotaKeys = {
  mine: ["user-quotas", "mine"] as const,
  user: (userId: string) => ["user-quotas", "user", userId] as const,
  project: (projectId: string) => [...projectKeys.scope(projectId), "user-quotas"] as const,
};

export function useMyQuotas({ enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: userQuotaKeys.mine,
    enabled,
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/profile/quotas"), "Could not load your resource quotas"),
  });
}

export function useUserQuotas(userId: string, { enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: userQuotaKeys.user(userId),
    enabled: enabled && Boolean(userId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/identity/users/{user_id}/quotas", {
          params: { path: { user_id: userId } },
        }),
        "Could not load user quotas"
      ),
  });
}

export function useProjectUserQuotas(projectId: string, { enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: userQuotaKeys.project(projectId),
    enabled: enabled && Boolean(projectId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/user-quotas", {
          params: { path: { project_id: projectId } },
        }),
        "Could not load project user quotas"
      ),
  });
}

export function useUpsertGlobalUserQuota(userId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({
      body,
      projectId,
    }: {
      body: UserQuotaUpsertRequest;
      projectId?: string | null;
    }) =>
      unwrap(
        await api.PUT("/api/v1/identity/users/{user_id}/quotas", {
          params: {
            path: { user_id: userId },
            ...(projectId ? { query: { project_id: projectId } } : {}),
          },
          body,
        }),
        "Could not save user quota"
      ),
    onSuccess: (_data, vars) => {
      qc.invalidateQueries({ queryKey: ["user-quotas"] });
      if (vars.projectId) {
        qc.invalidateQueries({ queryKey: projectKeys.scope(vars.projectId) });
      }
    },
  });
}

export function useDeleteGlobalUserQuota(userId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (projectId?: string | null) =>
      ensureOk(
        await api.DELETE("/api/v1/identity/users/{user_id}/quotas", {
          params: {
            path: { user_id: userId },
            ...(projectId ? { query: { project_id: projectId } } : {}),
          },
        }),
        "Could not remove user quota"
      ),
    onSuccess: (_data, projectId) => {
      qc.invalidateQueries({ queryKey: ["user-quotas"] });
      if (projectId) {
        qc.invalidateQueries({ queryKey: projectKeys.scope(projectId) });
      }
    },
  });
}

export function useUpsertProjectUserQuota(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({
      userId,
      body,
    }: {
      userId: string;
      body: UserQuotaUpsertRequest;
    }) =>
      unwrap(
        await api.PUT("/api/v1/projects/{project_id}/user-quotas/{user_id}", {
          params: { path: { project_id: projectId, user_id: userId } },
          body,
        }),
        "Could not save project user quota"
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["user-quotas"] });
      qc.invalidateQueries({ queryKey: projectKeys.scope(projectId) });
    },
  });
}

export function useDeleteProjectUserQuota(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (userId: string) =>
      ensureOk(
        await api.DELETE("/api/v1/projects/{project_id}/user-quotas/{user_id}", {
          params: { path: { project_id: projectId, user_id: userId } },
        }),
        "Could not remove project user quota"
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["user-quotas"] });
      qc.invalidateQueries({ queryKey: projectKeys.scope(projectId) });
    },
  });
}
