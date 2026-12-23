import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { ensureOk, unwrap } from "../api/errors";
import type { ObjectPermissionCreate } from "../api/types";
import { computeKeys } from "./compute";
import { projectKeys } from "./projects";

const enterpriseKeys = {
  providers: ["identity", "providers"] as const,
  roles: ["identity", "roles"] as const,
  permissions: ["identity", "permissions"] as const,
  acls: (projectId: string) => [...projectKeys.scope(projectId), "acl"] as const,
  metering: (projectId: string) => [...projectKeys.scope(projectId), "metering"] as const,
  showback: (projectId: string) => [...projectKeys.scope(projectId), "showback"] as const,
  rates: ["tenancy", "rates"] as const,
  nodePatches: (nodeId: string) => ["nodes", nodeId, "patches"] as const,
};

export function useHotPlugCpuMem(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: { vmId: string; vcpus?: number | null; memoryMib?: number | null; expectedGeneration: number }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/hot-plug/cpu-memory", {
          params: { path: { project_id: projectId, vm_id: v.vmId }, header: { "Idempotency-Key": `hpcm:${v.vmId}:${v.expectedGeneration}:${Date.now()}` } },
          body: { vcpus: v.vcpus ?? null, memory_mib: v.memoryMib ?? null, expected_generation: v.expectedGeneration },
        }),
        "Could not hot-plug CPU/memory"
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: projectKeys.scope(projectId) }),
  });
}

export function useHotPlugDiskAttach(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: { vmId: string; sizeGib?: number; diskId?: string; expectedGeneration: number }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/hot-plug/disks/attach", {
          params: { path: { project_id: projectId, vm_id: v.vmId }, header: { "Idempotency-Key": `hpda:${v.vmId}:${v.expectedGeneration}:${Date.now()}` } },
          body: { size_gib: v.sizeGib ?? null, disk_id: v.diskId ?? null, expected_generation: v.expectedGeneration },
        }),
        "Could not attach disk"
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: projectKeys.scope(projectId) }),
  });
}

export function useResizeVmDisk(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: { vmId: string; diskId: string; newCapacityGib: number; expectedGeneration: number }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/disks/resize", {
          params: { path: { project_id: projectId, vm_id: v.vmId }, header: { "Idempotency-Key": `grow:${v.vmId}:${v.expectedGeneration}:${Date.now()}` } },
          body: { disk_id: v.diskId, new_capacity_gib: v.newCapacityGib, expected_generation: v.expectedGeneration },
        }),
        "Could not resize disk"
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: projectKeys.scope(projectId) }),
  });
}

export function useCloneVm(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: { vmId: string; name: string; linked: boolean; expectedGeneration: number }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/clone", {
          params: { path: { project_id: projectId, vm_id: v.vmId }, header: { "Idempotency-Key": `clone:${v.vmId}:${v.expectedGeneration}:${Date.now()}` } },
          body: { name: v.name, linked: v.linked, expected_generation: v.expectedGeneration },
        }),
        "Could not clone VM"
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: computeKeys.vms(projectId) }),
  });
}

export function useEvacuateNode() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: {
      nodeId: string;
      reason: string;
      expectedVersion: number;
      dryRun?: boolean;
      strategy?: "auto" | "migrate" | "shutdown";
    }) =>
      unwrap(
        await api.POST("/api/v1/nodes/{node_id}/evacuate", {
          params: { path: { node_id: v.nodeId } },
          body: {
            reason: v.reason,
            expected_version: v.expectedVersion,
            dry_run: v.dryRun ?? false,
            timeout_seconds: 60,
            strategy: v.strategy ?? "auto",
          },
        }),
        "Could not evacuate host"
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["nodes"] });
      qc.invalidateQueries({ queryKey: ["tasks"] });
    },
  });
}

export function useHostPatchRuns(nodeId: string, { enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: enterpriseKeys.nodePatches(nodeId),
    enabled: enabled && Boolean(nodeId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/nodes/{node_id}/patches", { params: { path: { node_id: nodeId } } }),
        "Could not load host patch runs"
      ),
  });
}

export function useCheckHostPatches() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (nodeId: string) =>
      unwrap(
        await api.POST("/api/v1/nodes/{node_id}/patches/check", { params: { path: { node_id: nodeId } } }),
        "Could not inspect host patches"
      ),
    onSuccess: (_data, nodeId) => qc.invalidateQueries({ queryKey: enterpriseKeys.nodePatches(nodeId) }),
  });
}

export function useApplyHostPatches() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: { nodeId: string; stage: "verify" | "stage" | "complete"; notes?: string }) =>
      unwrap(
        await api.POST("/api/v1/nodes/{node_id}/patches/apply", {
          params: { path: { node_id: v.nodeId } },
          body: { stage: v.stage, notes: v.notes ?? "", reboot_if_needed: false },
        }),
        "Could not apply host patch stage"
      ),
    onSuccess: (_data, vars) => qc.invalidateQueries({ queryKey: enterpriseKeys.nodePatches(vars.nodeId) }),
  });
}

export function useIdentityProviders({ enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: enterpriseKeys.providers,
    enabled,
    queryFn: async () => unwrap(await api.GET("/api/v1/identity/providers"), "Could not load identity providers"),
  });
}

export function useCreateIdentityProvider() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: { name: string; kind: "oidc" | "ldap" | "saml"; config: Record<string, unknown> }) =>
      unwrap(
        await api.POST("/api/v1/identity/providers", { body: { name: v.name, kind: v.kind, enabled: true, config: v.config } }),
        "Could not create identity provider"
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: enterpriseKeys.providers }),
  });
}

export function useDeleteIdentityProvider() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (providerId: string) => {
      const outcome = await api.DELETE("/api/v1/identity/providers/{provider_id}", {
        params: { path: { provider_id: providerId } },
      });
      ensureOk(outcome, "Could not delete identity provider");
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: enterpriseKeys.providers }),
  });
}

export function useTestIdentityProvider() {
  return useMutation({
    mutationFn: async (providerId: string) =>
      unwrap(
        await api.POST("/api/v1/identity/providers/{provider_id}/test", { params: { path: { provider_id: providerId } } }),
        "Could not test identity provider"
      ),
  });
}

export function usePermissionCatalog({ enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: enterpriseKeys.permissions,
    enabled,
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/identity/permissions"), "Could not load RBAC permission catalog"),
  });
}

export function useCustomRoles({ enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: enterpriseKeys.roles,
    enabled,
    queryFn: async () => unwrap(await api.GET("/api/v1/identity/roles"), "Could not load custom roles"),
  });
}

export function useCreateCustomRole() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: { name: string; description: string; permissions: string[] }) =>
      unwrap(await api.POST("/api/v1/identity/roles", { body: v }), "Could not create custom role"),
    onSuccess: () => qc.invalidateQueries({ queryKey: enterpriseKeys.roles }),
  });
}

export function useUpdateCustomRole() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: { roleId: string; name: string; description: string; permissions: string[] }) =>
      unwrap(
        await api.PUT("/api/v1/identity/roles/{role_id}", {
          params: { path: { role_id: v.roleId } },
          body: { name: v.name, description: v.description, permissions: v.permissions },
        }),
        "Could not update custom role"
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: enterpriseKeys.roles });
      qc.invalidateQueries({ queryKey: ["identity", "users"] });
      qc.invalidateQueries({ queryKey: ["projects"] });
    },
  });
}

export function useDeleteCustomRole() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (roleId: string) => {
      const outcome = await api.DELETE("/api/v1/identity/roles/{role_id}", { params: { path: { role_id: roleId } } });
      ensureOk(outcome, "Could not delete custom role");
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: enterpriseKeys.roles }),
  });
}

export function useTenancyOverview(projectId: string) {
  return useQuery({
    queryKey: enterpriseKeys.metering(projectId),
    enabled: Boolean(projectId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/metering", { params: { path: { project_id: projectId } } }),
        "Could not load project metering"
      ),
  });
}

export function useSampleTenancy(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/metering/sample", { params: { path: { project_id: projectId } } }),
        "Could not record usage sample"
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: enterpriseKeys.metering(projectId) });
      qc.invalidateQueries({ queryKey: enterpriseKeys.showback(projectId) });
    },
  });
}

export function useShowback(projectId: string) {
  return useQuery({
    queryKey: enterpriseKeys.showback(projectId),
    enabled: Boolean(projectId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/showback", { params: { path: { project_id: projectId } } }),
        "Could not calculate showback"
      ),
  });
}

export function useUpdateProjectQuotas(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: { max_snapshot_bytes?: number; max_backup_bytes?: number; max_vms?: number }) =>
      unwrap(
        await api.PATCH("/api/v1/projects/{project_id}/quotas", { params: { path: { project_id: projectId } }, body }),
        "Could not update quotas"
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: projectKeys.list });
      qc.invalidateQueries({ queryKey: enterpriseKeys.metering(projectId) });
    },
  });
}

export function useObjectAcls(
  projectId: string,
  { resourceKind, resourceId, enabled = true }: { resourceKind?: string; resourceId?: string; enabled?: boolean } = {}
) {
  return useQuery({
    queryKey: [...enterpriseKeys.acls(projectId), resourceKind ?? "all", resourceId ?? "all"] as const,
    enabled: enabled && Boolean(projectId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/acl", {
          params: {
            path: { project_id: projectId },
            query: {
              ...(resourceKind ? { resource_kind: resourceKind } : {}),
              ...(resourceId ? { resource_id: resourceId } : {}),
            },
          },
        }),
        "Could not load project object ACLs"
      ),
  });
}

export function useGrantObjectAcl(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: ObjectPermissionCreate) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/acl", {
          params: { path: { project_id: projectId } },
          body,
        }),
        "Could not grant object ACL"
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: enterpriseKeys.acls(projectId) }),
  });
}

export function useRevokeObjectAcl(projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (aclId: string) => {
      const outcome = await api.DELETE("/api/v1/projects/{project_id}/acl/{acl_id}", {
        params: { path: { project_id: projectId, acl_id: aclId } },
      });
      ensureOk(outcome, "Could not revoke object ACL");
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: enterpriseKeys.acls(projectId) }),
  });
}
