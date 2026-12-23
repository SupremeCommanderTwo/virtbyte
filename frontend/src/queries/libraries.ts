import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { ensureOk, unwrap } from "../api/errors";
import type {
  ContentLibraryCreate,
  ContentLibraryItemCreate,
  ContentLibraryItemView,
  ContentLibrarySyncRequest,
  ContentLibraryView,
  CustomizationSpecCreate,
  CustomizationSpecView,
  LibraryImportRequest,
} from "../api/types";
import { imageKeys } from "./images";
import { projectKeys } from "./projects";
import { storageOpsKeys } from "./storage-ops";

const libraryKeys = {
  all: (projectId: string) => ["content-libraries", projectId] as const,
  items: (projectId: string, libraryId: string) => ["content-libraries", projectId, libraryId, "items"] as const,
  specs: (projectId: string) => ["customization-specs", projectId] as const,
};

export function useContentLibraries(projectId: string) {
  return useQuery({
    queryKey: libraryKeys.all(projectId),
    enabled: Boolean(projectId),
    queryFn: async (): Promise<ContentLibraryView[]> =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/content-libraries", {
          params: { path: { project_id: projectId } },
        }),
        "Could not load content libraries"
      ),
  });
}

export function useCreateContentLibrary(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: ContentLibraryCreate) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/content-libraries", {
          params: { path: { project_id: projectId } },
          body,
        }),
        "Could not create content library"
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: libraryKeys.all(projectId) }),
  });
}

export function useDeleteContentLibrary(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (libraryId: string) => {
      const outcome = await api.DELETE("/api/v1/projects/{project_id}/content-libraries/{library_id}", {
        params: { path: { project_id: projectId, library_id: libraryId } },
      });
      ensureOk(outcome, "Could not delete content library");
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: libraryKeys.all(projectId) }),
  });
}

export function useContentLibraryItems(projectId: string, libraryId: string | null) {
  return useQuery({
    queryKey: libraryKeys.items(projectId, libraryId ?? ""),
    enabled: Boolean(projectId && libraryId),
    queryFn: async (): Promise<ContentLibraryItemView[]> =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/content-libraries/{library_id}/items", {
          params: { path: { project_id: projectId, library_id: libraryId ?? "" } },
        }),
        "Could not load content library items"
      ),
  });
}

export function useAddContentLibraryItem(projectId: string, libraryId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: ContentLibraryItemCreate) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/content-libraries/{library_id}/items", {
          params: { path: { project_id: projectId, library_id: libraryId } },
          body,
        }),
        "Could not add catalog item"
      ),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: libraryKeys.all(projectId) });
      void qc.invalidateQueries({ queryKey: libraryKeys.items(projectId, libraryId) });
    },
  });
}

export function useDeleteContentLibraryItem(projectId: string, libraryId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (itemId: string) => {
      const outcome = await api.DELETE(
        "/api/v1/projects/{project_id}/content-libraries/{library_id}/items/{item_id}",
        { params: { path: { project_id: projectId, library_id: libraryId, item_id: itemId } } }
      );
      ensureOk(outcome, "Could not remove catalog item");
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: libraryKeys.all(projectId) });
      void qc.invalidateQueries({ queryKey: libraryKeys.items(projectId, libraryId) });
    },
  });
}

export function useSyncContentLibrary(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ libraryId, body }: { libraryId: string; body?: ContentLibrarySyncRequest }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/content-libraries/{library_id}/sync", {
          params: { path: { project_id: projectId, library_id: libraryId } },
          body: body ?? null,
        }),
        "Content library sync failed"
      ),
    onSuccess: (_res, vars) => {
      void qc.invalidateQueries({ queryKey: libraryKeys.all(projectId) });
      void qc.invalidateQueries({ queryKey: libraryKeys.items(projectId, vars.libraryId) });
    },
  });
}

export function useImportContentLibraryItem(projectId: string, libraryId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ itemId, body }: { itemId: string; body: LibraryImportRequest }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/content-libraries/{library_id}/items/{item_id}/import", {
          params: { path: { project_id: projectId, library_id: libraryId, item_id: itemId } },
          body,
        }),
        "Could not publish catalog item"
      ),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: libraryKeys.items(projectId, libraryId) });
      void qc.invalidateQueries({ queryKey: projectKeys.scope(projectId) });
      void qc.invalidateQueries({ queryKey: imageKeys.all(projectId) });
      void qc.invalidateQueries({ queryKey: storageOpsKeys.isos(projectId) });
    },
  });
}

export function useCustomizationSpecs(projectId: string) {
  return useQuery({
    queryKey: libraryKeys.specs(projectId),
    enabled: Boolean(projectId),
    queryFn: async (): Promise<CustomizationSpecView[]> =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/customization-specs", {
          params: { path: { project_id: projectId } },
        }),
        "Could not load customization specifications"
      ),
  });
}

export function useCreateCustomizationSpec(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: CustomizationSpecCreate) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/customization-specs", {
          params: { path: { project_id: projectId } },
          body,
        }),
        "Could not create customization specification"
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: libraryKeys.specs(projectId) }),
  });
}

export function useDeleteCustomizationSpec(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (specId: string) => {
      const outcome = await api.DELETE("/api/v1/projects/{project_id}/customization-specs/{spec_id}", {
        params: { path: { project_id: projectId, spec_id: specId } },
      });
      ensureOk(outcome, "Could not delete customization specification");
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: libraryKeys.specs(projectId) }),
  });
}

export function usePreviewCustomizationSpec(projectId: string) {
  return useMutation({
    mutationFn: async ({ specId, vmName }: { specId: string; vmName: string }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/customization-specs/{spec_id}/preview", {
          params: { path: { project_id: projectId, spec_id: specId } },
          body: { vm_name: vmName },
        }),
        "Could not preview customization specification"
      ),
  });
}
