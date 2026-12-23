import { useMutation } from "@tanstack/react-query";
import { api } from "../api/client";
import { unwrap } from "../api/errors";
import type { ConsoleProtocol } from "../api/types";

export function useConsoleGrant(projectId: string, vmId: string) {
  return useMutation({
    mutationFn: async (protocol: ConsoleProtocol = "vnc") => {
      const outcome = await api.POST("/api/v1/projects/{project_id}/vms/{vm_id}/console", {
        params: { path: { project_id: projectId, vm_id: vmId }, query: { protocol } },
      });
      return unwrap(outcome, `The console was refused (${outcome.response.status})`);
    },
  });
}
