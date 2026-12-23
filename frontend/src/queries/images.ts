import { collectPages } from "../api/pagination";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, csrfHeaders, notifyAuthenticationRequired } from "../api/client";
import { ApiError, ensureOk, unwrap } from "../api/errors";
import type { ImagePage, ImageView } from "../api/types";
import { sha256File } from "../lib/hash";
import { storageKeys } from "./storage";

const MAX_IMAGES = 100;
const IMAGES_PAGE_SIZE = 50;

export interface UploadProgress {
  label: string;
  fraction: number | null;
}

export const imageKeys = {
  all: (projectId: string) => ["images", projectId] as const,
  list: (projectId: string, readyOnly: boolean, search?: string) =>
    [...imageKeys.all(projectId), readyOnly ? "ready" : "any", search ?? ""] as const,
  detail: (projectId: string, imageId: string) => [...imageKeys.all(projectId), "detail", imageId] as const,
};

export function useImages(
  projectId: string,
  {
    readyOnly = false,
    enabled = true,
    refetchInterval,
  }: { readyOnly?: boolean; enabled?: boolean; refetchInterval?: number } = {}
) {
  return useQuery({
    queryKey: imageKeys.list(projectId, readyOnly),
    enabled: enabled && Boolean(projectId),
    refetchInterval,
    queryFn: ({ signal }) =>
      collectPages(async (after) =>
        unwrap(
          await api.GET("/api/v1/projects/{project_id}/images", {
            signal,
            params: { path: { project_id: projectId }, query: { limit: MAX_IMAGES, after, ready_only: readyOnly || undefined } },
          }),
          "Could not load images"
        )
      ),
  });
}

export function useInfiniteImages(
  projectId: string,
  {
    search,
    readyOnly = false,
    enabled = true,
    refetchInterval,
  }: { search?: string; readyOnly?: boolean; enabled?: boolean; refetchInterval?: number } = {}
) {
  const normalized = search?.trim() || undefined;
  return useInfiniteQuery({
    queryKey: [...imageKeys.list(projectId, readyOnly, normalized), "pages"] as const,
    enabled: enabled && Boolean(projectId),
    refetchInterval,
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page: ImagePage) => page.next_after ?? undefined,
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/images", {
          params: {
            path: { project_id: projectId },
            query: {
              limit: IMAGES_PAGE_SIZE,
              after: pageParam,
              search: normalized,
              ready_only: readyOnly || undefined,
            },
          },
        }),
        "Could not load images"
      ),
  });
}

export function useImage(projectId: string, imageId: string) {
  return useQuery({
    queryKey: imageKeys.detail(projectId, imageId),
    enabled: Boolean(projectId && imageId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/images/{image_id}", {
          params: { path: { project_id: projectId, image_id: imageId } },
        }),
        "Could not load image details"
      ),
  });
}

export function useUploadImage(projectId: string) {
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
    }): Promise<ImageView> => {
      onProgress({ label: "Computing checksum…", fraction: 0 });
      const sha256 = await sha256File(file, (fraction) =>
        onProgress({ label: `Hashing… ${Math.round(fraction * 100)}%`, fraction })
      );
      onProgress({ label: "Reserving image…", fraction: null });
      const reservation = unwrap(
        await api.POST("/api/v1/projects/{project_id}/images", {
          params: { path: { project_id: projectId } },
          body: {
            name,
            sha256,
            file_bytes: file.size,
            node_id: nodeId ?? undefined,
            pool_uuid: poolUuid ?? undefined,
          },
        }),
        "The reservation was refused",
        { 503: "Image storage is not configured" }
      );

      onProgress({ label: "Uploading… 0%", fraction: 0 });
      const uploaded = await sendContent(projectId, reservation.id, file, (fraction) =>
        onProgress({ label: `Uploading… ${Math.round(fraction * 100)}%`, fraction })
      );
      return uploaded ?? reservation;
    },
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: imageKeys.all(projectId) });
      queryClient.invalidateQueries({ queryKey: storageKeys.pools });
    },
  });
}

export function usePullImageFromUrl(projectId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({
      name,
      sourceUrl,
      nodeId,
      poolUuid,
      volumeName,
      expectedSha256,
    }: {
      name: string;
      sourceUrl: string;
      nodeId: string;
      poolUuid: string;
      volumeName?: string;
      expectedSha256?: string;
    }): Promise<ImageView> =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/images/pull-url", {
          params: { path: { project_id: projectId } },
          body: {
            name,
            source_url: sourceUrl,
            node_id: nodeId,
            pool_uuid: poolUuid,
            volume_name: volumeName || undefined,
            expected_sha256: expectedSha256 || undefined,
          },
        }),
        "Could not pull image from URL"
      ),
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: imageKeys.all(projectId) });
      queryClient.invalidateQueries({ queryKey: storageKeys.pools });
    },
  });
}

export function useDeleteImage(projectId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (imageId: string) => {
      const outcome = await api.DELETE("/api/v1/projects/{project_id}/images/{image_id}", {
        params: { path: { project_id: projectId, image_id: imageId } },
      });
      ensureOk(outcome, "Could not delete image");
    },
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: imageKeys.all(projectId) });
      queryClient.invalidateQueries({ queryKey: storageKeys.pools });
    },
  });
}

function sendContent(
  projectId: string,
  imageId: string,
  file: File,
  onProgress: (fraction: number) => void
): Promise<ImageView | null> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("PUT", `/api/v1/projects/${projectId}/images/${imageId}/content`);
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
        try {
          resolve(JSON.parse(xhr.responseText) as ImageView);
        } catch {
          resolve(null);
        }
        return;
      }
      if (xhr.status === 401) {
        notifyAuthenticationRequired();
      }
      reject(new ApiError(parseDetail(xhr.responseText) ?? "The upload was refused", xhr.status));
    };

    xhr.onerror = () => reject(new ApiError("The upload was interrupted by a network error", 0));
    xhr.onabort = () => reject(new ApiError("The upload was aborted", 0));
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
