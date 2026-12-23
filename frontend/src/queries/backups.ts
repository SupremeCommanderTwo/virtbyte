import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../api/client";
import { ensureOk, unwrap } from "../api/errors";
import type { BackupView, ManagedVm } from "../api/types";
import { intentKey } from "./management";
import { PROJECT_REFRESH_MS, projectKeys } from "./projects";

const backupKeys = {
  list: (projectId: string, vmId: string) => [...projectKeys.scope(projectId), "backups", vmId] as const,
  schedules: (projectId: string, vmId: string) => [...projectKeys.scope(projectId), "backup-schedules", vmId] as const,
};

type BackupChange =
  | { kind: "create"; name: string; quiesce?: boolean }
  | { kind: "restore"; backup: BackupView; confirmationName: string }
  | { kind: "delete"; backup: BackupView };

export function useBackups(projectId: string, vmId: string) {
  return useQuery({
    queryKey: backupKeys.list(projectId, vmId),
    enabled: Boolean(projectId && vmId),
    refetchInterval: PROJECT_REFRESH_MS,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/vms/{vm_id}/backups", {
          params: { path: { project_id: projectId, vm_id: vmId } },
        }),
        "Could not load backups"
      ),
  });
}

export function useChangeBackup(projectId: string, vm: ManagedVm) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (change: BackupChange) => {
      const path = { project_id: projectId, vm_id: vm.id };
      const outcome =
        change.kind === "create"
          ? await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/backups", {
              params: { path, header: intentKey(vm, `backup-create:${change.name}`) },
              body: { expected_generation: vm.generation, name: change.name, quiesce: change.quiesce ?? false },
            })
          : change.kind === "restore"
            ? await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/backups/{backup_id}/restore", {
                params: {
                  path: { ...path, backup_id: change.backup.id },
                  header: intentKey(vm, `backup-restore:${change.backup.id}:${change.confirmationName}`),
                },
                body: { expected_generation: vm.generation, confirmation_name: change.confirmationName },
              })
            : await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/backups/{backup_id}/delete", {
                params: {
                  path: { ...path, backup_id: change.backup.id },
                  header: intentKey(vm, `backup-delete:${change.backup.id}`),
                },
                body: { expected_generation: vm.generation },
              });
      ensureOk(outcome, `Backup request refused (${outcome.response.status})`);
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: projectKeys.scope(projectId) }),
  });
}

export function useBackupSchedules(projectId: string, vmId: string) {
  return useQuery({
    queryKey: backupKeys.schedules(projectId, vmId),
    enabled: Boolean(projectId && vmId),
    refetchInterval: PROJECT_REFRESH_MS,
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/projects/{project_id}/vms/{vm_id}/backup-schedules", {
          params: { path: { project_id: projectId, vm_id: vmId } },
        }),
        "Could not load backup schedules"
      ),
  });
}

export function useCreateBackupSchedule(projectId: string, vmId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (input: { name: string; cron_expr: string; retention_count: number }) =>
      unwrap(
        await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/backup-schedules", {
          params: { path: { project_id: projectId, vm_id: vmId } },
          body: input,
        }),
        "Could not create backup schedule"
      ),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: backupKeys.schedules(projectId, vmId) }),
  });
}

export function useDeleteBackupSchedule(projectId: string, vmId: string) {
  const queryClient = useQueryClient();

  return useMutation({
    mutationFn: async (scheduleId: string) => {
      const outcome = await api.DELETE("/api/v1/projects/{project_id}/vms/{vm_id}/backup-schedules/{schedule_id}", {
        params: { path: { project_id: projectId, vm_id: vmId, schedule_id: scheduleId } },
      });
      ensureOk(outcome, "Could not remove backup schedule");
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: backupKeys.schedules(projectId, vmId) }),
  });
}
