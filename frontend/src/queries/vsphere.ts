import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { ensureOk, unwrap } from "../api/errors";
import type {
  BulkTagVmActionRequest,
  TagAssignmentCreate,
  TagCategoryCreate,
  TagCreate,
  VappCreate,
  VappUpdate,
} from "../api/types";
import { PROJECT_REFRESH_MS, projectKeys } from "./projects";

function batchIntentKey(prefix: string): string {
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

const vsphereKeys = {
  categories: (projectId: string) => [...projectKeys.scope(projectId), "tag-categories"] as const,
  assignments: (projectId: string, filter?: { resourceKind?: string; resourceId?: string; tagId?: string }) =>
    [...projectKeys.scope(projectId), "tag-assignments", filter ?? {}] as const,
  vapps: (projectId: string) => [...projectKeys.scope(projectId), "vapps"] as const,
  vappPlan: (projectId: string, vappId: string, direction: "start" | "stop" | "snapshot") =>
    [...projectKeys.scope(projectId), "vapp-plan", vappId, direction] as const,
};

export function useTagCategories(projectId: string) {
  return useQuery({
    queryKey: vsphereKeys.categories(projectId),
    enabled: Boolean(projectId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/tags/categories", {
          params: { path: { project_id: projectId } },
        }),
        "Could not load tag categories"
      ),
  });
}

export function useTagAssignments(
  projectId: string,
  filter?: { resourceKind?: string; resourceId?: string; tagId?: string }
) {
  return useQuery({
    queryKey: vsphereKeys.assignments(projectId, filter),
    enabled: Boolean(projectId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/tags/assignments", {
          params: {
            path: { project_id: projectId },
            query: {
              resource_kind: filter?.resourceKind,
              resource_id: filter?.resourceId,
              tag_id: filter?.tagId,
            },
          },
        }),
        "Could not load tag assignments"
      ),
  });
}

export function useCreateTagCategory(projectId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (body: TagCategoryCreate) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/tags/categories", {
          params: { path: { project_id: projectId } },
          body,
        }),
        "Could not create tag category"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: vsphereKeys.categories(projectId) });
    },
  });
}

export function useDeleteTagCategory(projectId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (categoryId: string) =>
      ensureOk(
        await api.DELETE("/api/v1/projects/{project_id}/tags/categories/{category_id}", {
          params: { path: { project_id: projectId, category_id: categoryId } },
        }),
        "Could not delete tag category"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: projectKeys.scope(projectId) });
    },
  });
}

export function useCreateTag(projectId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async ({ categoryId, body }: { categoryId: string; body: TagCreate }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/tags/categories/{category_id}/tags", {
          params: { path: { project_id: projectId, category_id: categoryId } },
          body,
        }),
        "Could not create tag"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: vsphereKeys.categories(projectId) });
    },
  });
}

export function useDeleteTag(projectId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (tagId: string) =>
      ensureOk(
        await api.DELETE("/api/v1/projects/{project_id}/tags/{tag_id}", {
          params: { path: { project_id: projectId, tag_id: tagId } },
        }),
        "Could not delete tag"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: projectKeys.scope(projectId) });
    },
  });
}

export function useAssignTag(projectId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (body: TagAssignmentCreate) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/tags/assignments", {
          params: { path: { project_id: projectId } },
          body,
        }),
        "Could not assign tag"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: projectKeys.scope(projectId) });
    },
  });
}

export function useUnassignTag(projectId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (assignmentId: string) =>
      ensureOk(
        await api.DELETE("/api/v1/projects/{project_id}/tags/assignments/{assignment_id}", {
          params: { path: { project_id: projectId, assignment_id: assignmentId } },
        }),
        "Could not remove tag assignment"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: projectKeys.scope(projectId) });
    },
  });
}

export function useBulkTagVmAction(projectId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async ({ tagId, body }: { tagId: string; body: BulkTagVmActionRequest }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/tags/{tag_id}/bulk-vm-action", {
          params: {
            path: { project_id: projectId, tag_id: tagId },
            header: { "Idempotency-Key": batchIntentKey("tag-bulk") },
          },
          body,
        }),
        "Could not execute bulk tag action"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: projectKeys.scope(projectId) });
    },
  });
}

export function useVapps(projectId: string) {
  return useQuery({
    queryKey: vsphereKeys.vapps(projectId),
    enabled: Boolean(projectId),
    refetchInterval: PROJECT_REFRESH_MS,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/vapps", {
          params: { path: { project_id: projectId } },
        }),
        "Could not load vApps"
      ),
  });
}

export function useVappPlan(projectId: string, vappId: string, direction: "start" | "stop" | "snapshot") {
  return useQuery({
    queryKey: vsphereKeys.vappPlan(projectId, vappId, direction),
    enabled: Boolean(projectId && vappId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/vapps/{vapp_id}/plan", {
          params: { path: { project_id: projectId, vapp_id: vappId }, query: { direction } },
        }),
        "Could not preview vApp execution plan"
      ),
  });
}

export function useCreateVapp(projectId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (body: VappCreate) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/vapps", {
          params: { path: { project_id: projectId } },
          body,
        }),
        "Could not create vApp"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: vsphereKeys.vapps(projectId) });
    },
  });
}

export function useUpdateVapp(projectId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async ({ vappId, body }: { vappId: string; body: VappUpdate }) =>
      unwrap(
        await api.PUT("/api/v1/projects/{project_id}/vapps/{vapp_id}", {
          params: { path: { project_id: projectId, vapp_id: vappId } },
          body,
        }),
        "Could not update vApp"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: vsphereKeys.vapps(projectId) });
    },
  });
}

export function useDeleteVapp(projectId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (vappId: string) =>
      ensureOk(
        await api.DELETE("/api/v1/projects/{project_id}/vapps/{vapp_id}", {
          params: { path: { project_id: projectId, vapp_id: vappId } },
        }),
        "Could not delete vApp"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: projectKeys.scope(projectId) });
    },
  });
}

export function useRunVappAction(projectId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async ({
      vappId,
      direction,
      reason,
      snapshotNamePrefix,
    }: {
      vappId: string;
      direction: "start" | "stop" | "snapshot";
      reason?: string;
      snapshotNamePrefix?: string;
    }) => {
      const body = {
        reason: reason ?? "vApp orchestrated shutdown",
        snapshot_name_prefix: snapshotNamePrefix ?? "vapp-snap",
      };
      if (direction === "start") {
        return unwrap(
          await api.POST("/api/v1/projects/{project_id}/vapps/{vapp_id}/start", {
            params: { path: { project_id: projectId, vapp_id: vappId }, header: { "Idempotency-Key": batchIntentKey("vapp-start") } },
            body,
          }),
          "Could not start vApp"
        );
      }
      if (direction === "stop") {
        return unwrap(
          await api.POST("/api/v1/projects/{project_id}/vapps/{vapp_id}/stop", {
            params: { path: { project_id: projectId, vapp_id: vappId }, header: { "Idempotency-Key": batchIntentKey("vapp-stop") } },
            body,
          }),
          "Could not stop vApp"
        );
      }
      return unwrap(
        await api.POST("/api/v1/projects/{project_id}/vapps/{vapp_id}/snapshot", {
          params: { path: { project_id: projectId, vapp_id: vappId }, header: { "Idempotency-Key": batchIntentKey("vapp-snap") } },
          body,
        }),
        "Could not snapshot vApp"
      );
    },
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: projectKeys.scope(projectId) });
    },
  });
}
