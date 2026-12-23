import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, csrfHeaders, notifyAuthenticationRequired } from "../api/client";
import { ApiError, ensureOk, unwrap } from "../api/errors";
import type {
  CloneVolumeRequest,
  CreateStoragePolicyRequest,
  CreateStoragePoolRequest,
  CreateVolumeRequest,
  ManagedVm,
  OvaImportView,
  ResizeVolumeRequest,
  VolumeUploadResult,
} from "../api/types";
import { sha256File } from "../lib/hash";
import { imageKeys, type UploadProgress } from "./images";
import { intentKey } from "./management";
import { PROJECT_REFRESH_MS, projectKeys } from "./projects";
import { storageKeys } from "./storage";
import { templateKeys } from "./templates";

export const storageOpsKeys = {
  imageStorage: ["storage-ops", "image-storage"] as const,
  managedPools: ["storage-ops", "managed-pools"] as const,
  volumes: (nodeId: string, poolUuid: string) => ["storage-ops", "volumes", nodeId, poolUuid] as const,
  policies: ["storage-ops", "policies"] as const,
  isos: (projectId: string) => [...projectKeys.scope(projectId), "isos"] as const,
  ovaExports: (projectId: string, vmId: string) => [...projectKeys.scope(projectId), "ova-exports", vmId] as const,
};

export function useImageStorageStatus({ enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: storageOpsKeys.imageStorage,
    enabled,
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/storage/image-storage"), "Could not load image storage status"),
  });
}

export function useCreateStoragePool() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (body: CreateStoragePoolRequest) =>
      unwrap(await api.POST("/api/v1/storage/pools", { body }), "Could not create host storage pool"),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: storageOpsKeys.managedPools });
      queryClient.invalidateQueries({ queryKey: storageKeys.pools });
      queryClient.invalidateQueries({ queryKey: storageOpsKeys.imageStorage });
    },
  });
}

export function useRefreshStoragePool() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ nodeId, poolUuid }: { nodeId: string; poolUuid: string }) =>
      unwrap(
        await api.POST("/api/v1/storage/pools/{node_id}/{pool_uuid}/refresh", {
          params: { path: { node_id: nodeId, pool_uuid: poolUuid } },
        }),
        "Could not refresh storage pool"
      ),
    onSuccess: (_data, vars) => {
      queryClient.invalidateQueries({ queryKey: storageKeys.pools });
      queryClient.invalidateQueries({ queryKey: storageOpsKeys.imageStorage });
      queryClient.invalidateQueries({ queryKey: storageOpsKeys.volumes(vars.nodeId, vars.poolUuid) });
    },
  });
}

export function useDeleteStoragePool() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ nodeId, poolUuid, allNodes = false }: { nodeId: string; poolUuid: string; allNodes?: boolean }) => {
      const outcome = await api.DELETE("/api/v1/storage/pools/{node_id}/{pool_uuid}", {
        params: { path: { node_id: nodeId, pool_uuid: poolUuid }, query: allNodes ? { all_nodes: true } : undefined },
      });
      ensureOk(outcome, "Could not delete storage pool");
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: storageOpsKeys.managedPools });
      queryClient.invalidateQueries({ queryKey: storageKeys.pools });
      queryClient.invalidateQueries({ queryKey: storageOpsKeys.imageStorage });
    },
  });
}

export function usePoolVolumes(nodeId: string, poolUuid: string, { enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: storageOpsKeys.volumes(nodeId, poolUuid),
    enabled: enabled && Boolean(nodeId && poolUuid),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/storage/pools/{node_id}/{pool_uuid}/volumes", {
          params: { path: { node_id: nodeId, pool_uuid: poolUuid } },
        }),
        "Could not list pool volumes"
      ),
  });
}

export function useCreatePoolVolume(nodeId: string, poolUuid: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (body: CreateVolumeRequest) =>
      unwrap(
        await api.POST("/api/v1/storage/pools/{node_id}/{pool_uuid}/volumes", {
          params: { path: { node_id: nodeId, pool_uuid: poolUuid } },
          body,
        }),
        "Could not create volume"
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: storageOpsKeys.volumes(nodeId, poolUuid) }),
  });
}

export function poolVolumeDownloadUrl(nodeId: string, poolUuid: string, volumeName: string): string {
  return `/api/v1/storage/pools/${encodeURIComponent(nodeId)}/${encodeURIComponent(poolUuid)}/volumes/${encodeURIComponent(volumeName)}/content`;
}

export function useUploadPoolVolume(nodeId: string, poolUuid: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      file,
      volumeName,
      format = "raw",
      validateImage = false,
      onProgress,
    }: {
      file: File;
      volumeName: string;
      format?: "raw" | "qcow2";
      validateImage?: boolean;
      onProgress: (progress: UploadProgress) => void;
    }): Promise<VolumeUploadResult> => {
      onProgress({ label: "Hashing… 0%", fraction: 0 });
      const sha256 = await sha256File(file, (fraction) =>
        onProgress({ label: `Hashing… ${Math.round(fraction * 100)}%`, fraction })
      );
      onProgress({ label: "Uploading… 0%", fraction: 0 });
      const qs = new URLSearchParams({
        fmt: format,
        sha256,
        validate_image: validateImage ? "true" : "false",
      });
      const url = `/api/v1/storage/pools/${encodeURIComponent(nodeId)}/${encodeURIComponent(poolUuid)}/volumes/${encodeURIComponent(volumeName)}/content?${qs.toString()}`;
      const raw = await sendBinaryUpload("PUT", url, file, (f) =>
        onProgress({ label: `Uploading… ${Math.round(f * 100)}%`, fraction: f })
      );
      return JSON.parse(raw) as VolumeUploadResult;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: storageOpsKeys.volumes(nodeId, poolUuid) });
      queryClient.invalidateQueries({ queryKey: storageKeys.pools });
    },
  });
}

export function useClonePoolVolume(nodeId: string, poolUuid: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ targetPoolUuid, body }: { targetPoolUuid?: string; body: CloneVolumeRequest }) =>
      unwrap(
        await api.POST("/api/v1/storage/pools/{node_id}/{pool_uuid}/volumes/clone", {
          params: { path: { node_id: nodeId, pool_uuid: targetPoolUuid ?? poolUuid } },
          body,
        }),
        "Could not clone volume"
      ),
    onSuccess: (_data, vars) => {
      queryClient.invalidateQueries({ queryKey: storageOpsKeys.volumes(nodeId, poolUuid) });
      if (vars.targetPoolUuid && vars.targetPoolUuid !== poolUuid) {
        queryClient.invalidateQueries({ queryKey: storageOpsKeys.volumes(nodeId, vars.targetPoolUuid) });
      }
      queryClient.invalidateQueries({ queryKey: storageKeys.pools });
    },
  });
}

export function useResizePoolVolume(nodeId: string, poolUuid: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ volumeName, body }: { volumeName: string; body: ResizeVolumeRequest }) =>
      unwrap(
        await api.PATCH("/api/v1/storage/pools/{node_id}/{pool_uuid}/volumes/{volume_name}", {
          params: { path: { node_id: nodeId, pool_uuid: poolUuid, volume_name: volumeName } },
          body,
        }),
        "Could not resize volume"
      ),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: storageOpsKeys.volumes(nodeId, poolUuid) });
      queryClient.invalidateQueries({ queryKey: storageKeys.pools });
    },
  });
}

export function usePullPoolVolumeFromUrl(nodeId: string, poolUuid: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      sourceUrl,
      volumeName,
      mediaKind,
      expectedSha256,
    }: {
      sourceUrl: string;
      volumeName: string;
      mediaKind: "iso" | "image";
      expectedSha256?: string;
    }) =>
      unwrap(
        await api.POST("/api/v1/storage/pools/{node_id}/{pool_uuid}/volumes/pull", {
          params: { path: { node_id: nodeId, pool_uuid: poolUuid } },
          body: {
            source_url: sourceUrl,
            volume_name: volumeName,
            media_kind: mediaKind,
            expected_sha256: expectedSha256 || undefined,
          },
        }),
        "Could not pull volume from URL"
      ),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: storageOpsKeys.volumes(nodeId, poolUuid) });
      queryClient.invalidateQueries({ queryKey: storageKeys.pools });
    },
  });
}

export function useDeletePoolVolume(nodeId: string, poolUuid: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ volumeName, wipe = false }: { volumeName: string; wipe?: boolean }) => {
      const outcome = await api.DELETE("/api/v1/storage/pools/{node_id}/{pool_uuid}/volumes/{volume_name}", {
        params: { path: { node_id: nodeId, pool_uuid: poolUuid, volume_name: volumeName }, query: { wipe } },
      });
      ensureOk(outcome, "Could not delete volume");
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: storageOpsKeys.volumes(nodeId, poolUuid) });
      queryClient.invalidateQueries({ queryKey: storageKeys.pools });
    },
  });
}

export function useStoragePolicies() {
  return useQuery({
    queryKey: storageOpsKeys.policies,
    queryFn: async () => unwrap(await api.GET("/api/v1/storage/policies"), "Could not load storage policies"),
  });
}

export function useCreateStoragePolicy() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (body: CreateStoragePolicyRequest) =>
      unwrap(await api.POST("/api/v1/storage/policies", { body }), "Could not create storage policy"),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: storageOpsKeys.policies }),
  });
}

export function useDeleteStoragePolicy() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (policyId: string) => {
      const outcome = await api.DELETE("/api/v1/storage/policies/{policy_id}", {
        params: { path: { policy_id: policyId } },
      });
      ensureOk(outcome, "Could not delete storage policy");
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: storageOpsKeys.policies }),
  });
}

export function useIsos(projectId: string) {
  return useQuery({
    queryKey: storageOpsKeys.isos(projectId),
    enabled: Boolean(projectId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/storage/isos", {
          params: { path: { project_id: projectId } },
        }),
        "Could not load ISO library"
      ),
  });
}

export function useUploadIso(projectId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      file,
      name,
      nodeId,
      poolUuid,
      onProgress,
    }: {
      file: File;
      name: string;
      nodeId?: string | null;
      poolUuid?: string | null;
      onProgress: (progress: UploadProgress) => void;
    }) => {
      onProgress({ label: "Hashing ISO…", fraction: 0 });
      const sha256 = await sha256File(file, (fraction) =>
        onProgress({ label: `Hashing… ${Math.round(fraction * 100)}%`, fraction })
      );
      onProgress({ label: "Reserving ISO slot…", fraction: null });
      const reserved = unwrap(
        await api.POST("/api/v1/projects/{project_id}/storage/isos", {
          params: { path: { project_id: projectId } },
          body: {
            name,
            sha256,
            size_bytes: file.size,
            node_id: nodeId ?? undefined,
            pool_uuid: poolUuid ?? undefined,
          },
        }),
        "Could not reserve ISO"
      );
      onProgress({ label: "Uploading ISO… 0%", fraction: 0 });
      try {
        await sendBinaryUpload("PUT", `/api/v1/projects/${projectId}/storage/isos/${reserved.id}/content`, file, (f) =>
          onProgress({
            label: f >= 1 ? "Finalizing ISO on storage pool…" : `Uploading… ${Math.round(f * 100)}%`,
            fraction: f,
          })
        );
      } catch (error) {
        if (!(error instanceof ApiError && error.status === 401)) {
          try {
            await api.DELETE("/api/v1/projects/{project_id}/storage/isos/{iso_id}", {
              params: { path: { project_id: projectId, iso_id: reserved.id } },
            });
          } catch {
            // Ignore cleanup failure; the failed/uploading ISO can also be removed manually.
          }
        }
        throw error;
      }
    },
    onSettled: (_data, _err, vars) => {
      queryClient.invalidateQueries({ queryKey: storageOpsKeys.isos(projectId) });
      queryClient.invalidateQueries({ queryKey: storageKeys.pools });
      if (vars.nodeId && vars.poolUuid) {
        queryClient.invalidateQueries({ queryKey: storageOpsKeys.volumes(vars.nodeId, vars.poolUuid) });
      }
    },
  });
}

export function usePullIsoFromUrl(projectId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      name,
      sourceUrl,
      nodeId,
      poolUuid,
      expectedSha256,
    }: {
      name: string;
      sourceUrl: string;
      nodeId: string;
      poolUuid: string;
      expectedSha256?: string;
    }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/storage/isos/pull-url", {
          params: { path: { project_id: projectId } },
          body: {
            name,
            source_url: sourceUrl,
            node_id: nodeId,
            pool_uuid: poolUuid,
            expected_sha256: expectedSha256 || undefined,
          },
        }),
        "Could not pull ISO from URL"
      ),
    onSuccess: (_data, vars) => {
      queryClient.invalidateQueries({ queryKey: storageOpsKeys.isos(projectId) });
      queryClient.invalidateQueries({ queryKey: storageKeys.pools });
      queryClient.invalidateQueries({ queryKey: storageOpsKeys.volumes(vars.nodeId, vars.poolUuid) });
    },
  });
}

export function useDeleteIso(projectId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (isoId: string) => {
      const outcome = await api.DELETE("/api/v1/projects/{project_id}/storage/isos/{iso_id}", {
        params: { path: { project_id: projectId, iso_id: isoId } },
      });
      ensureOk(outcome, "Could not delete ISO");
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: storageOpsKeys.isos(projectId) }),
  });
}

export function useImportOva(projectId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      file,
      nodeId,
      poolUuid,
      onProgress,
    }: {
      file: File;
      nodeId?: string | null;
      poolUuid?: string | null;
      onProgress: (progress: UploadProgress) => void;
    }): Promise<OvaImportView> => {
      onProgress({ label: "Uploading OVA… 0%", fraction: 0 });
      const query = new URLSearchParams();
      if (nodeId && poolUuid) {
        query.set("node_id", nodeId);
        query.set("pool_uuid", poolUuid);
      }
      const qs = query.toString();
      const url = `/api/v1/projects/${projectId}/storage/ova/import${qs ? `?${qs}` : ""}`;
      const raw = await sendBinaryUpload("POST", url, file, (f) =>
        onProgress({
          label: f >= 1 ? "Importing OVA on storage pool…" : `Uploading OVA… ${Math.round(f * 100)}%`,
          fraction: f,
        })
      );
      return JSON.parse(raw) as OvaImportView;
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: imageKeys.all(projectId) });
      queryClient.invalidateQueries({ queryKey: templateKeys.all(projectId) });
      queryClient.invalidateQueries({ queryKey: storageKeys.pools });
    },
  });
}

export function useAttachIso(projectId: string, vm: ManagedVm) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (isoImageId: string | null) => {
      const outcome = await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/iso/attach", {
        params: {
          path: { project_id: projectId, vm_id: vm.id },
          header: intentKey(vm, `iso-attach:${isoImageId ?? "none"}`),
        },
        body: { iso_image_id: isoImageId, expected_generation: vm.generation },
      });
      ensureOk(outcome, "Could not update VM ISO");
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: projectKeys.scope(projectId) }),
  });
}

export function useMoveDisk(projectId: string, vm: ManagedVm) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ diskId, targetPoolId }: { diskId: string; targetPoolId: string }) => {
      const outcome = await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/disks/{disk_id}/move", {
        params: {
          path: { project_id: projectId, vm_id: vm.id, disk_id: diskId },
          header: intentKey(vm, `disk-move:${diskId}:${targetPoolId}`),
        },
        body: { target_pool_id: targetPoolId, expected_generation: vm.generation },
      });
      ensureOk(outcome, "Could not queue disk move");
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: projectKeys.scope(projectId) }),
  });
}

export function useOvaExports(projectId: string, vmId: string) {
  return useQuery({
    queryKey: storageOpsKeys.ovaExports(projectId, vmId),
    enabled: Boolean(projectId && vmId),
    refetchInterval: PROJECT_REFRESH_MS,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/vms/{vm_id}/ova-exports", {
          params: { path: { project_id: projectId, vm_id: vmId } },
        }),
        "Could not load OVA exports"
      ),
  });
}

export function useExportOva(projectId: string, vm: ManagedVm) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (name: string) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/ova-exports", {
          params: {
            path: { project_id: projectId, vm_id: vm.id },
            header: intentKey(vm, `ova-export:${name}`),
          },
          body: { name, expected_generation: vm.generation },
        }),
        "Could not queue OVA export"
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: projectKeys.scope(projectId) }),
  });
}

export function useDeleteOvaExport(projectId: string, vmId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (exportId: string) => {
      const outcome = await api.DELETE("/api/v1/projects/{project_id}/vms/{vm_id}/ova-exports/{export_id}", {
        params: { path: { project_id: projectId, vm_id: vmId, export_id: exportId } },
      });
      ensureOk(outcome, "Could not delete OVA export");
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: storageOpsKeys.ovaExports(projectId, vmId) }),
  });
}

function sendBinaryUpload(
  method: "POST" | "PUT",
  url: string,
  file: File,
  onProgress: (fraction: number) => void
): Promise<string> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open(method, url);
    xhr.withCredentials = true;
    xhr.setRequestHeader("content-type", "application/octet-stream");
    for (const [header, value] of Object.entries(csrfHeaders())) {
      xhr.setRequestHeader(header, value);
    }

    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable && event.total > 0) {
        onProgress(Math.min(1, event.loaded / event.total));
      }
    };

    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(xhr.responseText);
        return;
      }
      if (xhr.status === 401) {
        notifyAuthenticationRequired();
      }
      reject(new ApiError(parseDetail(xhr.responseText) ?? "Upload refused", xhr.status));
    };
    xhr.onerror = () => reject(new ApiError("Upload interrupted by network error", 0));
    xhr.onabort = () => reject(new ApiError("Upload aborted", 0));
    xhr.send(file);
  });
}

function parseDetail(body: string): string | null {
  try {
    const parsed = JSON.parse(body) as { detail?: unknown };
    return typeof parsed.detail === "string" && parsed.detail ? parsed.detail : null;
  } catch {
    return null;
  }
}
