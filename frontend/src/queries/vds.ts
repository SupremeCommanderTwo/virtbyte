import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { ensureOk, unwrap } from "../api/errors";
import type {
  DistributedPortGroupCreate,
  DistributedPortGroupUpdate,
  DistributedSwitchCreate,
  DistributedSwitchUpdate,
} from "../api/types";

const vdsKeys = {
  all: (clusterId?: string) => ["networking", "vds", clusterId ?? "all"] as const,
};

export function useDistributedSwitches(clusterId?: string) {
  return useQuery({
    queryKey: vdsKeys.all(clusterId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/networking/vds", {
          params: { query: { cluster_id: clusterId } },
        }),
        "Could not load distributed virtual switches"
      ),
  });
}

export function useCreateDistributedSwitch() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (body: DistributedSwitchCreate) =>
      unwrap(
        await api.POST("/api/v1/networking/vds", { body }),
        "Could not create distributed switch"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["networking", "vds"] });
    },
  });
}

export function useUpdateDistributedSwitch() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async ({ switchId, body }: { switchId: string; body: DistributedSwitchUpdate }) =>
      unwrap(
        await api.PUT("/api/v1/networking/vds/{switch_id}", {
          params: { path: { switch_id: switchId } },
          body,
        }),
        "Could not update distributed switch"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["networking", "vds"] });
    },
  });
}

export function useDeleteDistributedSwitch() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (switchId: string) =>
      ensureOk(
        await api.DELETE("/api/v1/networking/vds/{switch_id}", {
          params: { path: { switch_id: switchId } },
        }),
        "Could not delete distributed switch"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["networking", "vds"] });
    },
  });
}

export function useCreatePortGroup() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async ({ switchId, body }: { switchId: string; body: DistributedPortGroupCreate }) =>
      unwrap(
        await api.POST("/api/v1/networking/vds/{switch_id}/portgroups", {
          params: { path: { switch_id: switchId } },
          body,
        }),
        "Could not add port group"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["networking", "vds"] });
    },
  });
}

export function useUpdatePortGroup() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async ({
      switchId,
      portgroupId,
      body,
    }: {
      switchId: string;
      portgroupId: string;
      body: DistributedPortGroupUpdate;
    }) =>
      unwrap(
        await api.PUT("/api/v1/networking/vds/{switch_id}/portgroups/{portgroup_id}", {
          params: { path: { switch_id: switchId, portgroup_id: portgroupId } },
          body,
        }),
        "Could not update port group"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["networking", "vds"] });
    },
  });
}

export function useDeletePortGroup() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async ({ switchId, portgroupId }: { switchId: string; portgroupId: string }) =>
      ensureOk(
        await api.DELETE("/api/v1/networking/vds/{switch_id}/portgroups/{portgroup_id}", {
          params: { path: { switch_id: switchId, portgroup_id: portgroupId } },
        }),
        "Could not delete port group"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["networking", "vds"] });
    },
  });
}

export function useReconcileDistributedSwitch() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: async (switchId: string) =>
      unwrap(
        await api.POST("/api/v1/networking/vds/{switch_id}/reconcile", {
          params: { path: { switch_id: switchId } },
        }),
        "Could not reconcile switch across cluster hosts"
      ),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: ["networking", "vds"] });
      await client.invalidateQueries({ queryKey: ["networking", "networks"] });
    },
  });
}
