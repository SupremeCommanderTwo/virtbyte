import { collectPages } from "../api/pagination";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { ensureOk, unwrap } from "../api/errors";
import { keyFor } from "../api/idempotency";
import type { HardwareProfile, TemplatePage } from "../api/types";

const MAX_TEMPLATES = 100;
const TEMPLATES_PAGE_SIZE = 50;

export const templateKeys = {
  all: (projectId: string) => ["templates", projectId] as const,
  list: (projectId: string, search?: string) => [...templateKeys.all(projectId), search ?? ""] as const,
  detail: (projectId: string, templateId: string) => [...templateKeys.all(projectId), "detail", templateId] as const,
};

interface TemplateDraft {
  name: string;
  image: string;
  vcpus: number;
  memory: number;
  disk: number;
  hardware?: HardwareProfile;
}

export function useTemplates(projectId: string, { refetchInterval }: { refetchInterval?: number } = {}) {
  return useQuery({
    queryKey: templateKeys.list(projectId),
    enabled: Boolean(projectId),
    refetchInterval,
    queryFn: ({ signal }) =>
      collectPages(async (after) =>
        unwrap(
          await api.GET("/api/v1/projects/{project_id}/templates", {
            signal,
            params: { path: { project_id: projectId }, query: { limit: MAX_TEMPLATES, after } },
          }),
          "Could not load templates"
        )
      ),
  });
}

export function useInfiniteTemplates(
  projectId: string,
  { search, refetchInterval }: { search?: string; refetchInterval?: number } = {}
) {
  const normalized = search?.trim() || undefined;
  return useInfiniteQuery({
    queryKey: [...templateKeys.list(projectId, normalized), "pages"] as const,
    enabled: Boolean(projectId),
    refetchInterval,
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page: TemplatePage) => page.next_after ?? undefined,
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/templates", {
          params: {
            path: { project_id: projectId },
            query: { limit: TEMPLATES_PAGE_SIZE, after: pageParam, search: normalized },
          },
        }),
        "Could not load templates"
      ),
  });
}

export function useTemplate(projectId: string, templateId: string) {
  return useQuery({
    queryKey: templateKeys.detail(projectId, templateId),
    enabled: Boolean(projectId && templateId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/templates/{template_id}", {
          params: { path: { project_id: projectId, template_id: templateId } },
        }),
        "Could not load template details"
      ),
  });
}

export function useCreateTemplate(projectId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (draft: TemplateDraft) => {
      const outcome = await api.POST("/api/v1/projects/{project_id}/templates", {
        params: {
          path: { project_id: projectId },
          header: { "Idempotency-Key": keyFor(`template:${projectId}:${JSON.stringify(draft)}`) },
        },
        body: {
          name: draft.name.trim(),
          image_version_id: draft.image,
          vcpus: draft.vcpus,
          memory_mib: draft.memory,
          disk_gib: draft.disk,
          ...(draft.hardware ? { hardware: draft.hardware } : {}),
        },
      });
      ensureOk(outcome, `The template was refused (${outcome.response.status})`);
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: templateKeys.all(projectId) }),
  });
}
