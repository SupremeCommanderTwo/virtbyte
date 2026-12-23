import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { ensureOk, unwrap } from "../api/errors";
import type { FolderBulkActionRequest, FolderCreate, FolderItemAssign, FolderResourceKind, FolderUpdate } from "../api/types";
import { PROJECT_REFRESH_MS, projectKeys } from "./projects";

function batchIntentKey(prefix: string): string {
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

const folderKeys = {
  tree: (projectId: string) => [...projectKeys.scope(projectId), "folders"] as const,
};

export function useInventoryTree(projectId: string) {
  return useQuery({
    queryKey: folderKeys.tree(projectId),
    enabled: Boolean(projectId),
    refetchInterval: PROJECT_REFRESH_MS,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/folders", {
          params: { path: { project_id: projectId } },
        }),
        "Could not load inventory folders"
      ),
  });
}

export function useCreateFolder(projectId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (body: FolderCreate) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/folders", {
          params: { path: { project_id: projectId } },
          body,
        }),
        "Could not create folder"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: folderKeys.tree(projectId) });
    },
  });
}

export function useUpdateFolder(projectId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async ({ folderId, body }: { folderId: string; body: FolderUpdate }) =>
      unwrap(
        await api.PUT("/api/v1/projects/{project_id}/folders/{folder_id}", {
          params: { path: { project_id: projectId, folder_id: folderId } },
          body,
        }),
        "Could not update folder"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: folderKeys.tree(projectId) });
    },
  });
}

export function useDeleteFolder(projectId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (folderId: string) =>
      ensureOk(
        await api.DELETE("/api/v1/projects/{project_id}/folders/{folder_id}", {
          params: { path: { project_id: projectId, folder_id: folderId } },
        }),
        "Could not delete folder"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: folderKeys.tree(projectId) });
    },
  });
}

export function useAssignFolderItem(projectId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (body: FolderItemAssign) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/folders/items", {
          params: { path: { project_id: projectId } },
          body,
        }),
        "Could not place item in folder"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: folderKeys.tree(projectId) });
    },
  });
}

export function useUnassignFolderItem(projectId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async ({ resourceKind, resourceId }: { resourceKind: FolderResourceKind; resourceId: string }) =>
      ensureOk(
        await api.DELETE("/api/v1/projects/{project_id}/folders/items/{resource_kind}/{resource_id}", {
          params: { path: { project_id: projectId, resource_kind: resourceKind, resource_id: resourceId } },
        }),
        "Could not remove item from folder"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: folderKeys.tree(projectId) });
    },
  });
}

export function useFolderBulkVmAction(projectId: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async ({ folderId, body }: { folderId: string; body: FolderBulkActionRequest }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/folders/{folder_id}/bulk-vm-action", {
          params: {
            path: { project_id: projectId, folder_id: folderId },
            header: { "Idempotency-Key": batchIntentKey("folder-bulk") },
          },
          body,
        }),
        "Could not queue bulk folder VM action"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: projectKeys.scope(projectId) });
    },
  });
}
