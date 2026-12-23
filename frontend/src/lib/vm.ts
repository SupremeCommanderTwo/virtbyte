import type { ManagedVm } from "../api/types";

/** Whether administrators can manage a VM: only adopted, platform-created ones that still exist. */
export function isManageable(vm: ManagedVm): boolean {
  return vm.adopted && vm.origin === "provisioned" && !vm.deleted_at_unix_ms;
}

/** Whether the VM's console can be opened: it runs or is paused, and the report is current. */
export function isReachable(vm: ManagedVm): boolean {
  return (vm.observed_state === "running" || vm.observed_state === "paused") && !vm.stale;
}
