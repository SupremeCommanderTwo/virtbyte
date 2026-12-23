import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { ensureOk, unwrap } from "../api/errors";
import { PROJECT_REFRESH_MS, projectKeys } from "./projects";

const extensionKeys = {
  guestAgent: (projectId: string, vmId: string) => [...projectKeys.scope(projectId), "guest-agent", vmId] as const,
  nodeDevices: (nodeId: string) => ["nodes", nodeId, "host-devices"] as const,
  vmNics: (projectId: string, vmId: string) => [...projectKeys.scope(projectId), "nics", vmId] as const,
  backupTargets: (projectId: string) => [...projectKeys.scope(projectId), "backup-targets"] as const,
  sshKeys: (projectId: string) => [...projectKeys.scope(projectId), "ssh-keys"] as const,
  snippets: (projectId: string) => [...projectKeys.scope(projectId), "cloud-init-snippets"] as const,
};

export function useGuestAgentInspect(projectId: string, vmId: string, enabled = false) {
  return useQuery({
    queryKey: extensionKeys.guestAgent(projectId, vmId),
    enabled: Boolean(projectId && vmId && enabled),
    retry: false,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/vms/{vm_id}/guest-agent", {
          params: { path: { project_id: projectId, vm_id: vmId } },
        }),
        "Could not query QEMU Guest Agent"
      ),
  });
}

export function useGuestFreeze(projectId: string, vmId: string) {
  return useMutation({
    mutationFn: async (action: "freeze" | "thaw") => {
      if (action === "freeze") {
        return unwrap(
          await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/guest-agent/freeze", {
            params: { path: { project_id: projectId, vm_id: vmId } },
          }),
          "Could not freeze guest filesystems"
        );
      }
      return unwrap(
        await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/guest-agent/thaw", {
          params: { path: { project_id: projectId, vm_id: vmId } },
        }),
        "Could not thaw guest filesystems"
      );
    },
  });
}

export function useInjectGuestSshKeys(projectId: string, vmId: string) {
  return useMutation({
    mutationFn: async (input: { username: string; vault_key_ids?: string[]; keys?: string[]; append?: boolean }) => {
      const outcome = await api.PUT("/api/v1/projects/{project_id}/vms/{vm_id}/guest-agent/ssh-keys", {
        params: { path: { project_id: projectId, vm_id: vmId } },
        body: {
          username: input.username,
          vault_key_ids: input.vault_key_ids ?? [],
          keys: input.keys ?? [],
          append: input.append ?? false,
        },
      });
      ensureOk(outcome, "Could not inject SSH keys via QEMU Guest Agent");
    },
  });
}

export function useSetGuestPassword(projectId: string, vmId: string) {
  return useMutation({
    mutationFn: async (input: { username: string; password: string }) => {
      const outcome = await api.PUT("/api/v1/projects/{project_id}/vms/{vm_id}/guest-agent/password", {
        params: { path: { project_id: projectId, vm_id: vmId } },
        body: input,
      });
      ensureOk(outcome, "Could not reset guest password via QEMU Guest Agent");
    },
  });
}

export function useGuestFstrim(projectId: string, vmId: string) {
  return useMutation({
    mutationFn: async (input: { mountpoint?: string | null; minimum_bytes?: number } = {}) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/guest-agent/fstrim", {
          params: { path: { project_id: projectId, vm_id: vmId } },
          body: { mountpoint: input.mountpoint ?? null, minimum_bytes: input.minimum_bytes ?? 0 },
        }),
        "Could not run fstrim via QEMU Guest Agent"
      ),
  });
}

export function useSyncGuestTime(projectId: string, vmId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/guest-agent/time-sync", {
          params: { path: { project_id: projectId, vm_id: vmId } },
        }),
        "Could not sync guest clock via QEMU Guest Agent"
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: extensionKeys.guestAgent(projectId, vmId) }),
  });
}

export function useToggleGuestVcpus(projectId: string, vmId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (input: { cpus: string; online: boolean }) =>
      unwrap(
        await api.PUT("/api/v1/projects/{project_id}/vms/{vm_id}/guest-agent/vcpus", {
          params: { path: { project_id: projectId, vm_id: vmId } },
          body: input,
        }),
        "Could not update guest vCPUs via QEMU Guest Agent"
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: extensionKeys.guestAgent(projectId, vmId) }),
  });
}

export function useNodeHostDevices(nodeId: string) {
  return useQuery({
    queryKey: extensionKeys.nodeDevices(nodeId),
    enabled: Boolean(nodeId),
    refetchInterval: PROJECT_REFRESH_MS,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/nodes/{node_id}/host-devices", {
          params: { path: { node_id: nodeId } },
        }),
        "Could not load host PCI/USB devices"
      ),
  });
}

export function useSyncNodeHostDevices(nodeId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (capability?: string) =>
      unwrap(
        await api.POST("/api/v1/nodes/{node_id}/host-devices/sync", {
          params: { path: { node_id: nodeId }, query: capability ? { capability } : undefined },
        }),
        "Could not sync host devices from agent"
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: extensionKeys.nodeDevices(nodeId) }),
  });
}

export function useAttachVmHostDevice(projectId: string, vmId: string, nodeId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (input: { device_id: string; driver_name?: "vfio" | "kvm"; detach_host_driver?: boolean }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/host-devices/attach", {
          params: { path: { project_id: projectId, vm_id: vmId } },
          body: {
            device_id: input.device_id,
            managed: true,
            driver_name: input.driver_name ?? "vfio",
            detach_host_driver: input.detach_host_driver ?? true,
          },
        }),
        "Could not attach host passthrough device"
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: extensionKeys.nodeDevices(nodeId) }),
  });
}

export function useDetachVmHostDevice(projectId: string, vmId: string, nodeId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (input: { device_id: string; reattach_host_driver?: boolean }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/host-devices/detach", {
          params: { path: { project_id: projectId, vm_id: vmId } },
          body: {
            device_id: input.device_id,
            reattach_host_driver: input.reattach_host_driver ?? false,
          },
        }),
        "Could not detach host passthrough device"
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: extensionKeys.nodeDevices(nodeId) }),
  });
}

export function useVmNics(projectId: string, vmId: string) {
  return useQuery({
    queryKey: extensionKeys.vmNics(projectId, vmId),
    enabled: Boolean(projectId && vmId),
    refetchInterval: PROJECT_REFRESH_MS,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/vms/{vm_id}/nics", {
          params: { path: { project_id: projectId, vm_id: vmId } },
        }),
        "Could not load VM NICs"
      ),
  });
}

export function useBindNicSecurityGroup(projectId: string, vmId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (input: { mac: string; security_group_name: string | null; live?: boolean }) =>
      unwrap(
        await api.PUT("/api/v1/projects/{project_id}/vms/{vm_id}/nics/{mac}/security-group", {
          params: { path: { project_id: projectId, vm_id: vmId, mac: input.mac } },
          body: { security_group_name: input.security_group_name, live: input.live ?? true },
        }),
        "Could not update NIC security group"
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: extensionKeys.vmNics(projectId, vmId) }),
  });
}

export function useBackupTargets(projectId: string) {
  return useQuery({
    queryKey: extensionKeys.backupTargets(projectId),
    enabled: Boolean(projectId),
    refetchInterval: PROJECT_REFRESH_MS,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/backup-targets", {
          params: { path: { project_id: projectId } },
        }),
        "Could not load S3 backup targets"
      ),
  });
}

export function useCreateBackupTarget(projectId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (input: {
      name: string;
      kind?: "s3" | "s3-compatible";
      endpoint_url: string;
      bucket: string;
      region?: string;
      prefix?: string;
      access_key_id: string;
      secret_access_key: string;
      encryption_enabled?: boolean;
    }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/backup-targets", {
          params: { path: { project_id: projectId } },
          body: {
            name: input.name,
            kind: input.kind ?? "s3-compatible",
            endpoint_url: input.endpoint_url,
            bucket: input.bucket,
            region: input.region ?? "us-east-1",
            prefix: input.prefix ?? "virtbyte/",
            access_key_id: input.access_key_id,
            secret_access_key: input.secret_access_key,
            encryption_enabled: input.encryption_enabled ?? true,
          },
        }),
        "Could not create backup target"
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: extensionKeys.backupTargets(projectId) }),
  });
}

export function useDeleteBackupTarget(projectId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (targetId: string) => {
      const outcome = await api.DELETE("/api/v1/projects/{project_id}/backup-targets/{target_id}", {
        params: { path: { project_id: projectId, target_id: targetId } },
      });
      ensureOk(outcome, "Could not delete backup target");
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: extensionKeys.backupTargets(projectId) }),
  });
}

export function useSshKeys(projectId: string) {
  return useQuery({
    queryKey: extensionKeys.sshKeys(projectId),
    enabled: Boolean(projectId),
    refetchInterval: PROJECT_REFRESH_MS,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/ssh-keys", {
          params: { path: { project_id: projectId } },
        }),
        "Could not load project SSH keys"
      ),
  });
}

export function useCreateSshKey(projectId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (input: { name: string; public_key: string }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/ssh-keys", {
          params: { path: { project_id: projectId } },
          body: input,
        }),
        "Could not register SSH key"
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: extensionKeys.sshKeys(projectId) }),
  });
}

export function useDeleteSshKey(projectId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (keyId: string) => {
      const outcome = await api.DELETE("/api/v1/projects/{project_id}/ssh-keys/{key_id}", {
        params: { path: { project_id: projectId, key_id: keyId } },
      });
      ensureOk(outcome, "Could not delete SSH key");
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: extensionKeys.sshKeys(projectId) }),
  });
}

export function useCloudInitSnippets(projectId: string) {
  return useQuery({
    queryKey: extensionKeys.snippets(projectId),
    enabled: Boolean(projectId),
    refetchInterval: PROJECT_REFRESH_MS,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/cloud-init-snippets", {
          params: { path: { project_id: projectId } },
        }),
        "Could not load cloud-init snippets"
      ),
  });
}

export function useCreateCloudInitSnippet(projectId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (input: { name: string; description?: string | null; user_data: string; packages?: string[] }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/cloud-init-snippets", {
          params: { path: { project_id: projectId } },
          body: {
            name: input.name,
            description: input.description ?? null,
            user_data: input.user_data,
            packages: input.packages ?? [],
            default_username: null,
          },
        }),
        "Could not create cloud-init snippet"
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: extensionKeys.snippets(projectId) }),
  });
}

export function useDeleteCloudInitSnippet(projectId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (snippetId: string) => {
      const outcome = await api.DELETE("/api/v1/projects/{project_id}/cloud-init-snippets/{snippet_id}", {
        params: { path: { project_id: projectId, snippet_id: snippetId } },
      });
      ensureOk(outcome, "Could not delete cloud-init snippet");
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: extensionKeys.snippets(projectId) }),
  });
}
