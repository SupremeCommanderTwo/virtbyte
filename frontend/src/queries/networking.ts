import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { ensureOk, unwrap } from "../api/errors";
import type { components } from "../api/schema";
import type { SecurityRuleSpec } from "../api/types";
import { PROJECT_REFRESH_MS, projectKeys } from "./projects";

type VirtualNetworkCreate = components["schemas"]["VirtualNetworkCreate"];

const networkingKeys = {
  networks: (nodeId?: string) => ["networking", "networks", nodeId ?? "all"] as const,
  bonds: (nodeId?: string) => ["networking", "bonds", nodeId ?? "all"] as const,
  allocations: (projectId: string) => [...projectKeys.scope(projectId), "ip-allocations"] as const,
  securityGroups: (projectId: string) => [...projectKeys.scope(projectId), "security-groups"] as const,
};

export function useVirtualNetworks(nodeId?: string) {
  return useQuery({
    queryKey: networkingKeys.networks(nodeId),
    refetchInterval: PROJECT_REFRESH_MS,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/networking/networks", {
          params: { query: { node_id: nodeId } },
        }),
        "Could not load virtual networks"
      ),
  });
}

export function useCreateVirtualNetwork() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (body: VirtualNetworkCreate) =>
      unwrap(
        await api.POST("/api/v1/networking/networks", { body }),
        "Could not create virtual network"
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["networking"] }),
  });
}

export function useDeleteVirtualNetwork() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (networkId: string) => {
      const outcome = await api.DELETE("/api/v1/networking/networks/{network_id}", {
        params: { path: { network_id: networkId } },
      });
      ensureOk(outcome, "Could not delete virtual network");
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["networking"] }),
  });
}

export function useIpAllocations(projectId: string) {
  return useQuery({
    queryKey: networkingKeys.allocations(projectId),
    enabled: Boolean(projectId),
    refetchInterval: PROJECT_REFRESH_MS,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/ip-allocations", {
          params: { path: { project_id: projectId } },
        }),
        "Could not load IP allocations"
      ),
  });
}

export function useAllocateIp(projectId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (input: {
      virtual_network_id: string;
      vm_id: string | null;
      requested_ip: string | null;
      is_floating: boolean;
    }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/ip-allocations", {
          params: { path: { project_id: projectId } },
          body: {
            virtual_network_id: input.virtual_network_id,
            vm_id: input.vm_id,
            requested_ip: input.requested_ip,
            is_floating: input.is_floating,
          },
        }),
        "Could not allocate IP address"
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: networkingKeys.allocations(projectId) }),
  });
}

export function useBindFloatingIp(projectId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async ({ allocationId, vmId }: { allocationId: string; vmId: string | null }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/ip-allocations/{allocation_id}/floating", {
          params: { path: { project_id: projectId, allocation_id: allocationId } },
          body: { vm_id: vmId },
        }),
        "Could not update floating IP binding"
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: networkingKeys.allocations(projectId) }),
  });
}

export function useReleaseIp(projectId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (allocationId: string) => {
      const outcome = await api.DELETE("/api/v1/projects/{project_id}/ip-allocations/{allocation_id}", {
        params: { path: { project_id: projectId, allocation_id: allocationId } },
      });
      ensureOk(outcome, "Could not release IP allocation");
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: networkingKeys.allocations(projectId) }),
  });
}

export function useSecurityGroups(projectId: string) {
  return useQuery({
    queryKey: networkingKeys.securityGroups(projectId),
    enabled: Boolean(projectId),
    refetchInterval: PROJECT_REFRESH_MS,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/security-groups", {
          params: { path: { project_id: projectId } },
        }),
        "Could not load security groups"
      ),
  });
}

export function useCreateSecurityGroup(projectId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (input: { name: string; description: string | null; rules: SecurityRuleSpec[] }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/security-groups", {
          params: { path: { project_id: projectId } },
          body: input,
        }),
        "Could not create security group"
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: networkingKeys.securityGroups(projectId) }),
  });
}

export function useDeleteSecurityGroup(projectId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (groupId: string) => {
      const outcome = await api.DELETE("/api/v1/projects/{project_id}/security-groups/{group_id}", {
        params: { path: { project_id: projectId, group_id: groupId } },
      });
      ensureOk(outcome, "Could not delete security group");
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: networkingKeys.securityGroups(projectId) }),
  });
}

export function useApplySecurityGroup(projectId: string) {
  return useMutation({
    mutationFn: async ({ groupId, nodeId }: { groupId: string; nodeId: string }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/security-groups/{group_id}/apply/{node_id}", {
          params: { path: { project_id: projectId, group_id: groupId, node_id: nodeId } },
        }),
        "Could not sync security group to host"
      ),
  });
}

export function useHostBonds(nodeId?: string) {
  return useQuery({
    queryKey: networkingKeys.bonds(nodeId),
    refetchInterval: PROJECT_REFRESH_MS,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/networking/bonds", {
          params: { query: { node_id: nodeId } },
        }),
        "Could not load host bonds"
      ),
  });
}

export function useCreateHostBond() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (body: {
      node_id: string;
      name: string;
      mode: "balance-rr" | "active-backup" | "balance-xor" | "broadcast" | "802.3ad" | "balance-tlb" | "balance-alb";
      members: string[];
      mtu: number | null;
      miimon_ms: number;
      ipv4_cidr: string | null;
    }) =>
      unwrap(
        await api.POST("/api/v1/networking/bonds", { body }),
        "Could not create host bond"
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["networking"] }),
  });
}

export function useDeleteHostBond() {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (bondId: string) => {
      const outcome = await api.DELETE("/api/v1/networking/bonds/{bond_id}", {
        params: { path: { bond_id: bondId } },
      });
      ensureOk(outcome, "Could not delete host bond");
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["networking"] }),
  });
}
