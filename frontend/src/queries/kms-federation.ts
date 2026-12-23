import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { ensureOk, unwrap } from "../api/errors";
import type {
  DiskEncryptionBindRequest,
  FederationHeartbeatRequest,
  FederationSiteCreate,
  KmsKeyCreate,
} from "../api/types";

const kmsFederationKeys = {
  keys: (projectId?: string) => ["enterprise", "kms", "keys", projectId ?? "all"] as const,
  bindings: (projectId?: string) => ["enterprise", "kms", "bindings", projectId ?? "all"] as const,
  sites: ["enterprise", "federation", "sites"] as const,
  summary: ["enterprise", "federation", "summary"] as const,
};

export function useKmsKeys(projectId?: string) {
  return useQuery({
    queryKey: kmsFederationKeys.keys(projectId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/enterprise/kms/keys", {
          params: { query: { project_id: projectId } },
        }),
        "Could not load KMS keys"
      ),
  });
}

export function useCreateKmsKey() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (body: KmsKeyCreate) =>
      unwrap(
        await api.POST("/api/v1/enterprise/kms/keys", { body }),
        "Could not create KMS key"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["enterprise", "kms"] });
    },
  });
}

export function useRotateKmsKey() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (keyId: string) =>
      unwrap(
        await api.POST("/api/v1/enterprise/kms/keys/{key_id}/rotate", {
          params: { path: { key_id: keyId } },
        }),
        "Could not rotate KMS key"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["enterprise", "kms"] });
    },
  });
}

export function usePushKmsKeyToHosts() {
  return useMutation({
    mutationFn: async (keyId: string) =>
      unwrap(
        await api.POST("/api/v1/enterprise/kms/keys/{key_id}/push-hosts", {
          params: { path: { key_id: keyId } },
        }),
        "Could not push KMS secret to cluster hosts"
      ),
  });
}

export function useDeleteKmsKey() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (keyId: string) =>
      ensureOk(
        await api.DELETE("/api/v1/enterprise/kms/keys/{key_id}", {
          params: { path: { key_id: keyId } },
        }),
        "Could not delete KMS key"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["enterprise", "kms"] });
    },
  });
}

export function useDiskEncryptionBindings(projectId?: string) {
  return useQuery({
    queryKey: kmsFederationKeys.bindings(projectId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/enterprise/kms/bindings", {
          params: { query: { project_id: projectId } },
        }),
        "Could not load disk encryption bindings"
      ),
  });
}

export function useBindDiskEncryption() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async ({ diskId, body }: { diskId: string; body: DiskEncryptionBindRequest }) =>
      unwrap(
        await api.POST("/api/v1/enterprise/kms/disks/{disk_id}/bind", {
          params: { path: { disk_id: diskId } },
          body,
        }),
        "Could not bind KMS key to disk"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["enterprise", "kms"] });
    },
  });
}

export function useFederationSummary() {
  return useQuery({
    queryKey: kmsFederationKeys.summary,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/enterprise/federation/summary"),
        "Could not load federation quorum summary"
      ),
  });
}

export function useCreateFederationSite() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (body: FederationSiteCreate) =>
      unwrap(
        await api.POST("/api/v1/enterprise/federation/sites", { body }),
        "Could not register federation site"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["enterprise", "federation"] });
    },
  });
}

export function useDeleteFederationSite() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (siteId: string) =>
      ensureOk(
        await api.DELETE("/api/v1/enterprise/federation/sites/{site_id}", {
          params: { path: { site_id: siteId } },
        }),
        "Could not remove federation site"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["enterprise", "federation"] });
    },
  });
}

export function useRecordFederationHeartbeat() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async ({ siteId, body }: { siteId: string; body: FederationHeartbeatRequest }) =>
      unwrap(
        await api.POST("/api/v1/enterprise/federation/sites/{site_id}/heartbeat", {
          params: { path: { site_id: siteId } },
          body,
        }),
        "Could not record federation site heartbeat"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["enterprise", "federation"] });
    },
  });
}
