import { expect, type Locator, type Page, type Route } from "@playwright/test";
import type { Project, ProjectRoleView } from "../src/api/types";
import type { components } from "../src/api/schema";

const HA_REPLICA_ID = "01900000-0000-7000-8000-000000000200";
export const CLUSTER_ID = "01900000-0000-7000-8000-000000000001";
export const PROJECT_ID = "01900000-0000-7000-8000-000000000002";
export const NODE_ID = "01900000-0000-7000-8000-000000000011";
export const POOL_ID = "01900000-0000-7000-8000-000000000021";
export const POOL_UUID = "01900000-0000-7000-8000-000000000022";
export const NETWORK_ID = "01900000-0000-7000-8000-000000000031";
const NETWORK_UUID = "01900000-0000-7000-8000-000000000032";
const IMAGE_ID = "01900000-0000-7000-8000-000000000041";
const TEMPLATE_ID = "01900000-0000-7000-8000-000000000051";
export const RETAINED_DISK_ID = "01900000-0000-7000-8000-000000000061";
export const STOPPED_VM_ID = "01900000-0000-7000-8000-000000000071";
export const RUNNING_VM_ID = "01900000-0000-7000-8000-000000000072";
export const HELD_TASK_ID = "01900000-0000-7000-8000-000000000081";
const USER_ID = "01900000-0000-7000-8000-000000000091";
const OPERATOR_USER_ID = "01900000-0000-7000-8000-000000000092";
const AUDITOR_USER_ID = "01900000-0000-7000-8000-000000000093";
const CUSTOM_ROLE_ID = "01900000-0000-7000-8000-000000000191";

export const ED25519_TEST_KEY =
  "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl e2e@virtbyte";

const PROJECT: Project = {
  id: PROJECT_ID,
  name: "Default",
  max_vms: 20,
  max_vcpus: 64,
  max_memory_bytes: 128 * 1024 ** 3,
  max_snapshot_bytes: 512 * 1024 ** 3,
  max_backup_bytes: 1024 ** 4,
};

// Match the backend's built-in role grants and current ProjectRoleView contract.
const VIEWER_PERMISSIONS = ["vm.view", "disk.view", "storage.view", "network.view", "monitoring.view", "automation.view", "tenancy.view"];
const OPERATOR_PERMISSIONS = [...VIEWER_PERMISSIONS, "vm.operate", "vm.provision", "vm.console", "vm.snapshot", "vm.backup", "disk.manage", "storage.manage", "network.manage", "security_group.manage"];

function projectRole(roleId: string, roleName: string, permissions: string[]): ProjectRoleView {
  return { project_id: PROJECT_ID, role_id: roleId, role_name: roleName, scope: "all", permissions, effective_permissions: permissions };
}

export async function openSection(page: Page, label: string) {
  const nav = page.getByRole("navigation", { name: "Sections" });
  const escaped = label.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const button = nav.getByRole("button", { name: new RegExp(`^${escaped}(?: [0-9]+)?$`) });
  if (!(await button.isVisible())) {
    const filter = page.getByRole("textbox", { name: "Filter menu…" });
    await filter.fill(label);
    await button.click();
    await filter.clear();
    return button;
  }
  await button.click();
  return button;
}

export async function submitMutation(page: Page, button: Locator, pathname: string, method = "POST") {
  const [response] = await Promise.all([
    page.waitForResponse((response) =>
      response.request().method() === method && new URL(response.url()).pathname === pathname
    ),
    button.click(),
  ]);
  expect(response.ok(), `${method} ${pathname} returned ${response.status()}`).toBe(true);
}

interface RecordedCall {
  method: string;
  pathname: string;
  search: string;
  headers: Record<string, string>;
  body: unknown;
}

export interface MockState {
  mode: "local" | "oidc";
  authenticated: boolean;
  currentUsername: string;
  configureFailOnce: boolean;
  imageStorageConfigured: boolean;
  poolStorageReady: boolean;
  vms: Record<string, unknown>[];
  disks: Record<string, unknown>[];
  isos: Record<string, unknown>[];
  poolVolumes: Record<string, unknown>[];
  snapshots: Record<string, unknown>[];
  backups: Record<string, unknown>[];
  tasks: Record<string, unknown>[];
  users: Record<string, unknown>[];
  roles: Record<string, unknown>[];
  acls: Record<string, unknown>[];
  ipAllocations: Record<string, unknown>[];
  securityGroups: Record<string, unknown>[];
  calls: RecordedCall[];
  serialSent: string[];
  consoleGrantCount: number;
}

export function createInitialMockState(): MockState {
  const now = Date.now();
  return {
    mode: "local",
    authenticated: true,
    currentUsername: "admin",
    configureFailOnce: false,
    imageStorageConfigured: false,
    poolStorageReady: true,
    calls: [],
    serialSent: [],
    consoleGrantCount: 0,
    isos: [],
    poolVolumes: [
      {
        name: "ubuntu-base.qcow2",
        path: "/var/lib/libvirt/images/ubuntu-base.qcow2",
        volume_type: "file",
        format: "qcow2",
        capacity_bytes: 10 * 1024 ** 3,
        allocation_bytes: 2 * 1024 ** 3,
      },
    ],
    vms: [
      {
        id: STOPPED_VM_ID,
        project_id: PROJECT_ID,
        node_id: NODE_ID,
        node_name: "kvm-e2e-01",
        libvirt_uuid: "10000000-0000-4000-8000-000000000071",
        name: "app-stopped",
        vcpus: 2,
        memory_bytes: 2 * 1024 ** 3,
        generation: 4,
        desired_power: "stopped",
        adopted: true,
        display_name: "app-stopped",
        hardware: {
          firmware: "bios",
          cpu_mode: "host-passthrough",
          nic_model: "virtio",
          disk_bus: "virtio",
          disk_cache: "none",
          video: "virtio",
          graphics: "vnc",
          balloon: true,
          rng: true,
        },
        deleted_at_unix_ms: null,
        origin: "provisioned",
        image_version_id: IMAGE_ID,
        iso_image_id: null,
        storage_policy_id: null,
        observed_state: "stopped",
        stale: false,
        active_task_id: null,
        drift_kind: null,
        drift_detected_at_unix_ms: null,
      },
      {
        id: RUNNING_VM_ID,
        project_id: PROJECT_ID,
        node_id: NODE_ID,
        node_name: "kvm-e2e-01",
        libvirt_uuid: "10000000-0000-4000-8000-000000000072",
        name: "db-running",
        vcpus: 4,
        memory_bytes: 4 * 1024 ** 3,
        generation: 7,
        desired_power: "running",
        adopted: true,
        display_name: "db-running",
        hardware: {
          firmware: "uefi",
          cpu_mode: "host-passthrough",
          nic_model: "virtio",
          disk_bus: "virtio",
          disk_cache: "none",
          video: "virtio",
          graphics: "vnc",
          balloon: true,
          rng: true,
        },
        deleted_at_unix_ms: null,
        origin: "provisioned",
        image_version_id: IMAGE_ID,
        iso_image_id: null,
        storage_policy_id: null,
        observed_state: "running",
        stale: false,
        active_task_id: null,
        drift_kind: null,
        drift_detected_at_unix_ms: null,
      },
    ],
    disks: [
      {
        id: RETAINED_DISK_ID,
        vm_id: "01900000-0000-7000-8000-000000000099",
        origin_vm_id: "01900000-0000-7000-8000-000000000099",
        pool_id: POOL_ID,
        volume_name: "virtbyte-old-data1.qcow2",
        role: "data",
        slot: 1,
        attachment_epoch: 1,
        capacity_bytes: 10 * 1024 ** 3,
        image_version_id: null,
        state: "RETAINED",
        vm_name: "retired-db",
        vm_deleted: true,
        vm_generation: 3,
        attached_vm_id: null,
        attached_slot: null,
        attachment_state: null,
        cleanup_retired: false,
        created_at_unix_ms: now - 3_600_000,
      },
    ],
    snapshots: [],
    backups: [],
    tasks: [
      {
        id: HELD_TASK_ID,
        vm_id: STOPPED_VM_ID,
        node_id: NODE_ID,
        kind: "CONFIGURE",
        generation: 4,
        status: "HELD",
        stage: "agent_delivery",
        attempts: 3,
        last_error: "Simulated transient timeout awaiting operator",
        requires_operator: true,
        retry_of: null,
        recovery_reason: null,
        observed_state: "stopped",
        created_at_unix_ms: now - 120_000,
        updated_at_unix_ms: now - 60_000,
        deadline_unix_ms: now + 600_000,
      },
    ],
    users: [
      {
        id: USER_ID,
        username: "admin",
        display_name: "Alex Mercer",
        full_name: "Alex Mercer",
        email: "admin@virtbyte.local",
        job_title: "Platform Administrator",
        avatar_url: null,
        bio: null,
        timezone: "UTC",
        platform_admin: true,
        disabled: false,
        issuer: "local://accounts",
        project_roles: [projectRole("01900000-0000-7000-8000-000000000201", "Project Admin", [...OPERATOR_PERMISSIONS, "member.manage"])],
        created_at_unix_ms: now - 86_400_000,
      },
      {
        id: OPERATOR_USER_ID,
        username: "operator",
        display_name: "Dana Scully",
        full_name: "Dana Scully",
        email: "operator@virtbyte.local",
        job_title: "Infrastructure Operator",
        avatar_url: null,
        bio: null,
        timezone: "UTC",
        platform_admin: false,
        disabled: false,
        issuer: "local://accounts",
        project_roles: [projectRole("01900000-0000-7000-8000-000000000202", "Operator", OPERATOR_PERMISSIONS)],
        created_at_unix_ms: now - 86_400_000,
      },
      {
        id: AUDITOR_USER_ID,
        username: "auditor",
        display_name: "Sam Rivera",
        full_name: "Sam Rivera",
        email: "auditor@virtbyte.local",
        job_title: "Security Auditor",
        avatar_url: null,
        bio: null,
        timezone: "UTC",
        platform_admin: false,
        disabled: false,
        issuer: "local://accounts",
        project_roles: [projectRole("01900000-0000-7000-8000-000000000203", "Viewer", VIEWER_PERMISSIONS)],
        created_at_unix_ms: now - 86_400_000,
      },
    ],
    roles: [
      {
        id: CUSTOM_ROLE_ID,
        name: "snapshot-operator",
        description: "Inspect VMs and manage snapshots",
        permissions: ["vm.view", "vm.snapshot"],
        created_at_unix_ms: now - 86_400_000,
        available_catalog: [
          "vm.view",
          "vm.operate",
          "vm.provision",
          "vm.configure",
          "vm.snapshot",
          "vm.backup",
          "vm.delete",
          "storage.manage",
          "network.manage",
          "identity.manage",
          "tenancy.view",
          "tenancy.manage",
        ],
      },
    ],
    acls: [],
    ipAllocations: [
      {
        id: "01900000-0000-7000-8000-000000000211",
        virtual_network_id: NETWORK_ID,
        project_id: PROJECT_ID,
        vm_id: null,
        ip_address: "10.20.0.50",
        is_floating: true,
        bound_vm_id: null,
        mac: null,
        created_at_unix_ms: now - 3_600_000,
      },
    ],
    securityGroups: [
      {
        id: "01900000-0000-7000-8000-000000000221",
        project_id: PROJECT_ID,
        name: "web-ingress",
        description: "Allow HTTP and HTTPS",
        rules: [{ direction: "in", action: "accept", protocol: "tcp", port_start: 443, port_end: 443, cidr: "0.0.0.0/0", priority: 400 }],
        created_at_unix_ms: now - 3_600_000,
      },
    ],
  };
}

function fulfillJson(route: Route, body: unknown, status = 200): Promise<void> {
  return route.fulfill({
    status,
    contentType: "application/json",
    body: JSON.stringify(body),
  });
}

export async function installMockControlPlane(page: Page, state: MockState): Promise<void> {
  const now = Date.now();

  await page.routeWebSocket(/\/api\/v1\/projects\/.*\/console-sessions\/.*\/stream/, (ws) => {
    ws.onMessage((message) => {
      const text = typeof message === "string" ? message : Buffer.from(message).toString("utf-8");
      state.serialSent.push(text);
      ws.send(`echo: ${text}`);
    });
  });

  const currentUser = () => state.users.find((u) => u.username === state.currentUsername) ?? state.users[0];

  await page.route("**/*", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const pathname = url.pathname;

    if (!pathname.startsWith("/auth/") && !pathname.startsWith("/api/v1/")) {
      return route.continue();
    }

    if (pathname === "/auth/session") {
      const current = currentUser();
      return fulfillJson(route, {
        mode: state.mode,
        authenticated: state.authenticated,
        display_name: state.authenticated ? String(current.display_name) : null,
        platform_admin: state.authenticated ? Boolean(current.platform_admin) : false,
        project_roles: state.authenticated ? current.project_roles : [],
        csrf_token: state.authenticated ? "e2e-csrf-token" : null,
        user_id: state.authenticated ? current.id : null,
        username: state.authenticated ? current.username : null,
        email: state.authenticated ? current.email : null,
        avatar_url: state.authenticated ? current.avatar_url : null,
        locale: state.authenticated ? (current.locale ?? null) : null,
        can_sign_out: true,
      });
    }

    if (pathname === "/auth/local/login" && request.method() === "POST") {
      const body = request.postDataJSON() as { username?: string; password?: string };
      const matched = state.users.find((u) => u.username === body.username && body.password === u.username);
      if (matched) {
        state.authenticated = true;
        state.currentUsername = String(matched.username);
        return fulfillJson(route, {
          mode: "local",
          authenticated: true,
          display_name: matched.display_name,
          platform_admin: Boolean(matched.platform_admin),
          project_roles: matched.project_roles,
          csrf_token: "e2e-csrf-token",
          user_id: matched.id,
          username: matched.username,
          email: matched.email,
          avatar_url: matched.avatar_url,
          can_sign_out: true,
        });
      }
      return fulfillJson(route, { detail: "Invalid username or password." }, 401);
    }

    if (pathname === "/auth/logout" && request.method() === "POST") {
      state.authenticated = false;
      return fulfillJson(route, { signed_out: true });
    }

    if (!state.authenticated && pathname.startsWith("/api/v1/")) {
      return fulfillJson(route, { detail: "authentication required" }, 401);
    }

    if (request.method() !== "GET") {
      let parsedBody: unknown = null;
      try {
        parsedBody = request.postDataJSON();
      } catch {
        parsedBody = request.postData();
      }
      state.calls.push({
        method: request.method(),
        pathname,
        search: url.search,
        headers: request.headers(),
        body: parsedBody,
      });
    }

    if (request.method() === "GET") {
      if (pathname === "/api/v1/projects") {
        return fulfillJson(route, {
          items: [PROJECT],
          next_after: null,
        });
      }
      if (pathname === `/api/v1/projects/${PROJECT_ID}`) return fulfillJson(route, PROJECT);
      if (pathname === `/api/v1/projects/${PROJECT_ID}/usage`) {
        return fulfillJson(route, {
          used_vms: state.vms.filter((vm) => vm.deleted_at_unix_ms == null).length,
          used_vcpus: 6,
          used_memory_bytes: 6 * 1024 ** 3,
          max_vms: 20,
          max_vcpus: 64,
          max_memory_bytes: 128 * 1024 ** 3,
        });
      }
      if (pathname === "/api/v1/clusters") {
        return fulfillJson(route, {
          items: [{ id: CLUSTER_ID, name: "Default", created_at_unix_ms: now - 86_400_000 }],
          next_after: null,
        });
      }
      if (pathname === `/api/v1/clusters/${CLUSTER_ID}`) {
        return fulfillJson(route, { id: CLUSTER_ID, name: "Default", created_at_unix_ms: now - 86_400_000 });
      }
      if (pathname === `/api/v1/clusters/${CLUSTER_ID}/enrollments`) {
        return fulfillJson(route, { items: [], next_after: null });
      }
      if (pathname === "/api/v1/nodes") {
        return fulfillJson(route, {
          items: [
            {
              id: NODE_ID,
              name: "kvm-e2e-01",
              cluster_id: CLUSTER_ID,
              cluster_name: "Default",
              status: "online",
              maintenance: false,
              maintenance_reason: null,
              configuration_version: 1,
              last_seen_at_unix_ms: now - 2000,
              hostname: "kvm-e2e-01.local",
              logical_cpus: 32,
              memory_total_bytes: 128 * 1024 ** 3,
              vm_count: state.vms.length,
            },
          ],
          next_after: null,
        });
      }
      if (pathname === `/api/v1/nodes/${NODE_ID}`) {
        return fulfillJson(route, {
          summary: {
            id: NODE_ID,
            name: "kvm-e2e-01",
            cluster_id: CLUSTER_ID,
            cluster_name: "Default",
            status: "online",
            maintenance: false,
            maintenance_reason: null,
            configuration_version: 1,
            last_seen_at_unix_ms: now - 2000,
            hostname: "kvm-e2e-01.local",
            logical_cpus: 32,
            memory_total_bytes: 128 * 1024 ** 3,
            vm_count: state.vms.length,
          },
          endpoint: "https://10.0.0.11:8443",
          capabilities: ["vm-actions-v1", "vm-provision-v1", "vm-console-vnc-v1", "vm-snapshot-v1"],
          connection_error: null,
          host_error: null,
          hypervisor_error: null,
          host_stale: false,
          hypervisor_stale: false,
          host: {
            hostname: "kvm-e2e-01.local",
            os: "Fedora Linux 43",
            kernel: "6.19.14",
            architecture: "x86_64",
            logical_cpus: 32,
            memory_total_bytes: 128 * 1024 ** 3,
            memory_available_bytes: 96 * 1024 ** 3,
          },
          hypervisor: {
            driver: "QEMU",
            kvm_supported: true,
            libvirt_version: 11006000,
            hypervisor_version: 10001005,
          },
        });
      }
      if (pathname === "/api/v1/nodes/tasks/held") {
        return fulfillJson(route, {
          items: state.tasks.filter((task) => task.requires_operator),
          next_before: null,
        });
      }
      if (pathname === "/api/v1/storage/image-storage") {
        return fulfillJson(route, {
          configured: state.imageStorageConfigured,
          source: state.imageStorageConfigured ? "database" : "unconfigured",
          image_dir: state.imageStorageConfigured ? "/var/lib/virtbyte/images" : null,
          default_suggested_dir: "/var/lib/virtbyte/images",
          running_in_container: false,
          sandbox_tools_available: true,
          pool_storage_ready: state.poolStorageReady,
        });
      }
      if (pathname === `/api/v1/projects/${PROJECT_ID}/storage/isos`) {
        return fulfillJson(route, state.isos);
      }
      if (pathname === `/api/v1/storage/pools/${NODE_ID}/${POOL_UUID}/volumes`) {
        return fulfillJson(route, state.poolVolumes);
      }
      if (pathname === "/api/v1/storage/policies/compliance") {
        return fulfillJson(route, { compliant_count: 0, drifted_count: 0, items: [] });
      }
      if (
        pathname === "/api/v1/storage/policies" ||
        pathname === "/api/v1/storage/datastore-clusters" ||
        pathname === "/api/v1/storage/managed-pools"
      ) {
        return fulfillJson(route, []);
      }
      if (pathname === "/api/v1/storage/pools" && request.method() === "GET") {
        return fulfillJson(route, {
          items: [
            {
              id: POOL_ID,
              pool_uuid: POOL_UUID,
              name: "nvme-pool",
              type: "dir",
              state: "running",
              capacity_bytes: 500 * 1024 ** 3,
              allocation_bytes: 100 * 1024 ** 3,
              available_bytes: 400 * 1024 ** 3,
              target_path: "/var/lib/libvirt/images",
              node_id: NODE_ID,
              node_name: "kvm-e2e-01",
              cluster_id: CLUSTER_ID,
              cluster_name: "Default",
              stale: false,
            },
          ],
          next_after: null,
        });
      }
      if (pathname === "/api/v1/networks") {
        return fulfillJson(route, {
          items: [
            {
              id: NETWORK_ID,
              network_uuid: NETWORK_UUID,
              name: "br-prod",
              active: true,
              bridge: "br0",
              forward_mode: "bridge",
              node_id: NODE_ID,
              node_name: "kvm-e2e-01",
              cluster_id: CLUSTER_ID,
              cluster_name: "Default",
              stale: false,
            },
          ],
          next_after: null,
        });
      }
      if (pathname === `/api/v1/projects/${PROJECT_ID}/images`) {
        return fulfillJson(route, {
          items: [
            {
              id: IMAGE_ID,
              name: "ubuntu-24.04",
              state: "READY",
              source_sha256: "a".repeat(64),
              source_bytes: 600 * 1024 ** 2,
              sha256: "b".repeat(64),
              file_bytes: 600 * 1024 ** 2,
              virtual_bytes: 10 * 1024 ** 3,
              source_format: "qcow2",
              error_code: null,
              node_id: NODE_ID,
              pool_uuid: POOL_UUID,
              volume_name: "ubuntu-base.qcow2",
              storage_kind: "libvirt_pool",
              created_at_unix_ms: now - 3600_000,
            },
          ],
          next_after: null,
        });
      }
      if (pathname === `/api/v1/projects/${PROJECT_ID}/templates`) {
        return fulfillJson(route, {
          items: [
            {
              id: TEMPLATE_ID,
              name: "small-ubuntu",
              image_version_id: IMAGE_ID,
              vcpus: 2,
              memory_mib: 2048,
              disk_gib: 20,
              hardware: {},
              created_at_unix_ms: now - 3600_000,
            },
          ],
          next_after: null,
        });
      }
      if (pathname === `/api/v1/projects/${PROJECT_ID}/vms`) {
        return fulfillJson(route, { items: state.vms, next_after: null });
      }
      if (pathname.startsWith(`/api/v1/projects/${PROJECT_ID}/vms/`) && pathname.endsWith("/snapshots")) {
        return fulfillJson(route, state.snapshots);
      }
      if (pathname.startsWith(`/api/v1/projects/${PROJECT_ID}/vms/`) && pathname.endsWith("/backups")) {
        return fulfillJson(route, state.backups);
      }
      if (pathname.startsWith(`/api/v1/projects/${PROJECT_ID}/vms/`) && pathname.endsWith("/backup-schedules")) {
        return fulfillJson(route, []);
      }
      if (pathname.startsWith(`/api/v1/projects/${PROJECT_ID}/vms/`) && pathname.endsWith("/fault-tolerance")) {
        return fulfillJson(route, null);
      }
      if (pathname.startsWith(`/api/v1/projects/${PROJECT_ID}/vms/`) && pathname.endsWith("/guest-agent")) {
        return fulfillJson(route, { interfaces: [], filesystems: [] });
      }
      if (pathname.startsWith(`/api/v1/projects/${PROJECT_ID}/vms/`)) {
        const parts = pathname.split("/");
        const vmId = parts[6];
        if (parts.length === 7) {
          const found = state.vms.find((vm) => vm.id === vmId);
          return found ? fulfillJson(route, found) : fulfillJson(route, { detail: "Not found" }, 404);
        }
        return fulfillJson(route, []);
      }
      if (pathname === `/api/v1/projects/${PROJECT_ID}/disks` || pathname === `/api/v1/projects/${PROJECT_ID}/attachable-disks`) {
        return fulfillJson(route, { items: state.disks, next_after: null });
      }
      if (pathname === `/api/v1/projects/${PROJECT_ID}/tasks`) {
        return fulfillJson(route, { items: state.tasks, next_before: null });
      }
      if (pathname === "/api/v1/events/stream" || pathname === `/api/v1/projects/${PROJECT_ID}/events/stream`) {
        return route.fulfill({ contentType: "text/event-stream", body: "retry: 60000\n: connected\n\n" });
      }
      if (pathname === `/api/v1/projects/${PROJECT_ID}/events` || pathname === "/api/v1/events" || pathname === "/api/v1/vms") {
        return fulfillJson(route, { items: [], next_before: null, next_after: null });
      }
      if (pathname === "/api/v1/monitoring/capacity") {
        return fulfillJson(route, {
          total_cpus: 32,
          reserved_vcpus: 6,
          total_memory_bytes: 128 * 1024 ** 3,
          reserved_memory_bytes: 6 * 1024 ** 3,
          avg_cpu_utilization_pct: 12,
          avg_memory_utilization_pct: 5,
          estimated_remaining_small_vms: 13,
          saturation_status: "HEALTHY",
        } satisfies components["schemas"]["CapacityForecastView"]);
      }
      if (pathname === "/api/v1/cluster/ha") {
        return fulfillJson(route, {
          this_backend_id: HA_REPLICA_ID,
          multi_replica_ready: false,
          cross_replica_console_grants_enabled: false,
          leases: [],
          replicas: [{
            id: HA_REPLICA_ID,
            hostname: "backend-e2e-01",
            version: "0.1.0",
            started_at_unix_ms: now,
            last_heartbeat_at_unix_ms: now,
          }],
        } satisfies components["schemas"]["HaClusterStatusView"]);
      }
      if (pathname.endsWith("/resilience/policy")) {
        return fulfillJson(route, {
          cluster_id: CLUSTER_ID,
          ha_enabled: false,
          drs_enabled: false,
          drs_mode: "manual",
          drs_threshold_percent: 25,
          fencing_enabled: false,
        });
      }
      if (pathname === `/api/v1/projects/${PROJECT_ID}/metering`) {
        return fulfillJson(route, {
          project_id: PROJECT_ID,
          sample_count: 0,
          vcpu_hours: 0,
          memory_gib_hours: 0,
          storage_gib_hours: 0,
        });
      }
      if (pathname === `/api/v1/projects/${PROJECT_ID}/showback`) {
        return fulfillJson(route, {
          project_id: PROJECT_ID,
          window_hours: 24,
          vcpu_cost: 0,
          memory_cost: 0,
          storage_cost: 0,
          total_cost: 0,
        });
      }
      if (pathname === "/api/v1/tenancy/rates") {
        return fulfillJson(route, { vcpu_hour_rate: 0.02, memory_gib_hour_rate: 0.01, storage_gib_hour_rate: 0.001 });
      }
      if (pathname === "/api/v1/profile") {
        return fulfillJson(route, currentUser());
      }
      if (pathname === "/api/v1/profile/quotas") {
        const current = currentUser();
        return fulfillJson(route, {
          user_id: current.id,
          global_quota: null,
          project_quotas: [],
        });
      }
      if (pathname === `/api/v1/projects/${PROJECT_ID}/placement/capacity`) {
        return fulfillJson(route, {
          nodes: [
            {
              id: NODE_ID,
              name: "kvm-e2e-01",
              cluster_id: CLUSTER_ID,
              online: true,
              maintenance: false,
              can_provision: true,
              can_receive_images: true,
              can_cloud_init: true,
              can_retained_disks: true,
              logical_cpus: 16,
              available_vcpus: 16,
              memory_total_bytes: 32 * 1024 ** 3,
              available_memory_bytes: 32 * 1024 ** 3,
            },
          ],
          pools: [
            {
              id: POOL_ID,
              name: "nvme-pool",
              node_id: NODE_ID,
              supported: true,
              running: true,
              free_bytes: 400 * 1024 ** 3,
            },
          ],
          networks: [
            {
              id: NETWORK_ID,
              name: "br-prod",
              node_id: NODE_ID,
              active: true,
            },
          ],
        });
      }
      if (pathname === "/api/v1/identity/users") {
        if (!currentUser().platform_admin) {
          return fulfillJson(route, { detail: "Platform administrator role required." }, 403);
        }
        return fulfillJson(route, state.users);
      }
      if (pathname === "/api/v1/identity/roles") {
        return fulfillJson(route, state.roles);
      }
      if (pathname === `/api/v1/projects/${PROJECT_ID}/acl`) {
        const kind = url.searchParams.get("resource_kind");
        const filtered = kind ? state.acls.filter((a) => a.resource_kind === kind) : state.acls;
        return fulfillJson(route, filtered);
      }
      if (pathname === `/api/v1/projects/${PROJECT_ID}/ip-allocations`) {
        return fulfillJson(route, state.ipAllocations);
      }
      if (pathname === `/api/v1/projects/${PROJECT_ID}/security-groups`) {
        return fulfillJson(route, state.securityGroups);
      }
      if (pathname.includes("/metrics/")) {
        return fulfillJson(route, []);
      }
      return fulfillJson(route, []);
    }

    if (pathname === "/api/v1/profile" && request.method() === "PATCH") {
      const body = request.postDataJSON() as Record<string, unknown>;
      const current = currentUser();
      Object.assign(current, body);
      return fulfillJson(route, current);
    }

    if (pathname === "/api/v1/profile/locale" && request.method() === "PATCH") {
      const body = request.postDataJSON() as { locale?: string | null };
      const current = currentUser();
      current.locale = body.locale ?? null;
      return fulfillJson(route, { locale: current.locale });
    }

    if (pathname === `/api/v1/projects/${PROJECT_ID}/acl` && request.method() === "POST") {
      if (!currentUser().platform_admin) {
        return fulfillJson(route, { detail: "Platform administrator role required." }, 403);
      }
      const body = request.postDataJSON() as Record<string, unknown>;
      const created = {
        id: `01900000-0000-7000-8000-${String(301 + state.acls.length).padStart(12, "0")}`,
        project_id: PROJECT_ID,
        subject_user_id: body.subject_user_id,
        resource_kind: body.resource_kind,
        resource_id: body.resource_id,
        role_id: body.role_id ?? null,
        permissions: body.permissions ?? [],
        created_at_unix_ms: Date.now(),
      };
      state.acls.push(created);
      return fulfillJson(route, created, 201);
    }

    if (pathname.startsWith(`/api/v1/projects/${PROJECT_ID}/acl/`) && request.method() === "DELETE") {
      if (!currentUser().platform_admin) {
        return fulfillJson(route, { detail: "Platform administrator role required." }, 403);
      }
      const aclId = pathname.split("/")[6];
      state.acls = state.acls.filter((a) => a.id !== aclId);
      return route.fulfill({ status: 204 });
    }

    if (pathname === "/api/v1/storage/pools" && request.method() === "POST") {
      const body = request.postDataJSON() as Record<string, unknown>;
      return fulfillJson(
        route,
        {
          id: "01900000-0000-7000-8000-000000000601",
          node_id: NODE_ID,
          cluster_id: body.cluster_id ?? null,
          libvirt_uuid: POOL_UUID,
          name: String(body.name ?? "nfs-shared"),
          pool_type: String(body.pool_type ?? "netfs"),
          target_path: String(body.target_path ?? "/mnt/nfs"),
          shared: Boolean(body.shared),
          shared_key: body.shared ? `netfs://${String(body.source_host ?? "10.0.0.99")}:2049${String(body.source_path ?? "/exports")}` : null,
          source_config: {},
          autostart: true,
          state: "ACTIVE",
          error: null,
          created_at_unix_ms: Date.now(),
        },
        201
      );
    }

    if (pathname === `/api/v1/projects/${PROJECT_ID}/storage/isos/pull-url` && request.method() === "POST") {
      const body = request.postDataJSON() as Record<string, unknown>;
      const isoId = `01900000-0000-7000-8000-${String(state.isos.length + 601).padStart(12, "0")}`;
      const row = {
        id: isoId,
        project_id: PROJECT_ID,
        name: String(body.name ?? "pulled.iso"),
        sha256: "e".repeat(64),
        size_bytes: 2 * 1024 ** 2,
        state: "READY",
        node_id: body.node_id ?? NODE_ID,
        pool_uuid: body.pool_uuid ?? POOL_UUID,
        volume_name: String(body.name ?? "pulled.iso"),
        storage_kind: "libvirt_pool",
        created_at_unix_ms: Date.now(),
      };
      state.isos.push(row);
      return fulfillJson(route, row, 201);
    }

    if (pathname === `/api/v1/projects/${PROJECT_ID}/storage/ova/import` && request.method() === "POST") {
      return fulfillJson(
        route,
        {
          image_id: IMAGE_ID,
          template_id: TEMPLATE_ID,
          name: "e2e-appliance-template",
          vcpus: 2,
          memory_mib: 2048,
          disk_gib: 10,
          image_state: "READY",
        },
        201
      );
    }

    if (pathname === `/api/v1/projects/${PROJECT_ID}/storage/isos` && request.method() === "POST") {
      const body = request.postDataJSON() as Record<string, unknown>;
      const isoId = `01900000-0000-7000-8000-${String(state.isos.length + 501).padStart(12, "0")}`;
      const row = {
        id: isoId,
        project_id: PROJECT_ID,
        name: String(body.name ?? "upload.iso"),
        sha256: String(body.sha256 ?? "a".repeat(64)),
        size_bytes: Number(body.size_bytes ?? 0),
        state: "RESERVED",
        node_id: body.node_id ?? null,
        pool_uuid: body.pool_uuid ?? null,
        volume_name: body.pool_uuid ? String(body.name ?? "upload.iso") : null,
        created_at_unix_ms: Date.now(),
      };
      state.isos.push(row);
      return fulfillJson(route, row, 202);
    }

    if (
      pathname.startsWith(`/api/v1/projects/${PROJECT_ID}/storage/isos/`) &&
      pathname.endsWith("/content") &&
      request.method() === "PUT"
    ) {
      const isoId = pathname.split("/")[7];
      const target = state.isos.find((item) => item.id === isoId);
      if (target) target.state = "READY";
      return fulfillJson(route, target ?? { id: isoId, state: "READY" });
    }

    if (pathname === `/api/v1/storage/pools/${NODE_ID}/${POOL_UUID}/volumes/pull` && request.method() === "POST") {
      const body = request.postDataJSON() as Record<string, unknown>;
      const volName = String(body.volume_name ?? "pulled.qcow2");
      const fmt = body.media_kind === "iso" ? "raw" : "qcow2";
      const created = {
        name: volName,
        path: `/var/lib/libvirt/images/${volName}`,
        volume_type: "file",
        format: fmt,
        capacity_bytes: 4 * 1024 ** 3,
        allocation_bytes: 512 * 1024 ** 2,
      };
      state.poolVolumes.push(created);
      return fulfillJson(
        route,
        {
          volume: created,
          sha256: "f".repeat(64),
          file_bytes: 512 * 1024 ** 2,
          virtual_bytes: fmt === "qcow2" ? 4 * 1024 ** 3 : 0,
          source_format: fmt,
        },
        201
      );
    }

    if (pathname === `/api/v1/storage/pools/${NODE_ID}/${POOL_UUID}/volumes/clone` && request.method() === "POST") {
      const body = request.postDataJSON() as Record<string, unknown>;
      const src = state.poolVolumes.find((v) => v.name === body.source_volume_name);
      const created = {
        name: String(body.target_volume_name),
        path: `/var/lib/libvirt/images/${String(body.target_volume_name)}`,
        volume_type: "file",
        format: src?.format ?? "qcow2",
        capacity_bytes: src?.capacity_bytes ?? 10 * 1024 ** 3,
        allocation_bytes: src?.allocation_bytes ?? 2 * 1024 ** 3,
      };
      state.poolVolumes.push(created);
      return fulfillJson(route, created, 201);
    }

    if (pathname.startsWith(`/api/v1/storage/pools/${NODE_ID}/${POOL_UUID}/volumes/`)) {
      const parts = pathname.split("/");
      const volName = decodeURIComponent(parts[8] ?? "");
      if (parts[9] === "content" && request.method() === "PUT") {
        const created = {
          name: volName,
          path: `/var/lib/libvirt/images/${volName}`,
          volume_type: "file",
          format: url.searchParams.get("fmt") ?? "raw",
          capacity_bytes: 1024 ** 2,
          allocation_bytes: 1024 ** 2,
        };
        state.poolVolumes.push(created);
        return fulfillJson(route, {
          volume: created,
          sha256: "d".repeat(64),
          file_bytes: 1024 ** 2,
          virtual_bytes: 1024 ** 2,
          source_format: created.format,
        });
      }
      if (request.method() === "PATCH") {
        const body = request.postDataJSON() as Record<string, unknown>;
        const target = state.poolVolumes.find((v) => v.name === volName);
        if (target) target.capacity_bytes = Number(body.capacity_gib ?? 20) * 1024 ** 3;
        return fulfillJson(route, target ?? { name: volName });
      }
      if (request.method() === "DELETE") {
        state.poolVolumes = state.poolVolumes.filter((v) => v.name !== volName);
        return route.fulfill({ status: 204 });
      }
    }

    if (pathname === "/api/v1/identity/users" && request.method() === "POST") {
      const body = request.postDataJSON() as Record<string, unknown>;
      const created = {
        id: `01900000-0000-7000-8000-${String(92 + state.users.length).padStart(12, "0")}`,
        username: body.username,
        display_name: body.display_name,
        full_name: body.full_name ?? null,
        email: body.email ?? null,
        job_title: body.job_title ?? null,
        avatar_url: body.avatar_url ?? null,
        bio: body.bio ?? null,
        timezone: body.timezone ?? "UTC",
        platform_admin: Boolean(body.platform_admin),
        disabled: false,
        issuer: "local://accounts",
        project_roles: body.project_roles ?? [],
        created_at_unix_ms: Date.now(),
      };
      state.users.push(created);
      return fulfillJson(route, created, 201);
    }

    if (pathname.startsWith("/api/v1/identity/users/")) {
      const uid = pathname.split("/")[5];
      if (request.method() === "PATCH") {
        const body = request.postDataJSON() as Record<string, unknown>;
        const target = state.users.find((u) => u.id === uid);
        if (!target) return fulfillJson(route, { detail: "User not found." }, 404);
        Object.assign(target, body);
        return fulfillJson(route, target);
      }
      if (request.method() === "DELETE") {
        state.users = state.users.filter((u) => u.id !== uid);
        return route.fulfill({ status: 204 });
      }
    }

    if (pathname === `/api/v1/projects/${PROJECT_ID}/provision` || pathname === `/api/v1/projects/${PROJECT_ID}/schedule`) {
      const payload = request.postDataJSON() as Record<string, unknown>;
      const vmId = "01900000-0000-7000-8000-000000000079";
      const taskId = "01900000-0000-7000-8000-000000000089";
      state.vms.unshift({
        id: vmId,
        project_id: PROJECT_ID,
        node_id: NODE_ID,
        node_name: "kvm-e2e-01",
        libvirt_uuid: "10000000-0000-4000-8000-000000000079",
        name: String(payload.name),
        vcpus: Number(payload.vcpus ?? 2),
        memory_bytes: Number(payload.memory_mib ?? 2048) * 1024 ** 2,
        generation: 1,
        desired_power: "stopped",
        adopted: true,
        display_name: String(payload.name),
        hardware: payload.hardware ?? {},
        deleted_at_unix_ms: null,
        origin: "provisioned",
        image_version_id: (payload.image_version_id as string | null) ?? null,
        iso_image_id: null,
        storage_policy_id: null,
        observed_state: "stopped",
        stale: false,
        active_task_id: null,
        drift_kind: null,
        drift_detected_at_unix_ms: null,
      });
      return fulfillJson(route, { vm_id: vmId, task_id: taskId, task_url: `/tasks/${taskId}`, replayed: false }, 202);
    }

    if (pathname.endsWith("/configure")) {
      if (state.configureFailOnce) {
        state.configureFailOnce = false;
        return fulfillJson(route, { detail: "Transient configure backend error" }, 503);
      }
      const payload = request.postDataJSON() as Record<string, unknown>;
      const vm = state.vms.find((item) => item.id === STOPPED_VM_ID);
      if (vm) {
        vm.generation = Number(vm.generation) + 1;
        vm.vcpus = Number(payload.vcpus ?? vm.vcpus);
        vm.memory_bytes = Number(payload.memory_mib ?? 2048) * 1024 ** 2;
      }
      return fulfillJson(
        route,
        { vm_id: STOPPED_VM_ID, task_id: "01900000-0000-7000-8000-000000000090", task_url: "/tasks/cfg", replayed: false },
        202
      );
    }

    if (pathname === `/api/v1/projects/${PROJECT_ID}/placement/preflight` && request.method() === "POST") {
      return fulfillJson(route, { ok: true, global_errors: [], candidates: [] });
    }

    if (pathname.endsWith("/snapshots")) {
      const payload = request.postDataJSON() as Record<string, unknown>;
      const snapId = "01900000-0000-7000-8000-000000000101";
      state.snapshots.push({
        id: snapId,
        name: String(payload.name),
        description: payload.description ?? null,
        state: "READY",
        error: null,
        vcpus: 2,
        memory_mib: 2048,
        live: false,
        include_memory: false,
        created_at_unix_ms: Date.now(),
      });
      return fulfillJson(
        route,
        {
          vm_id: STOPPED_VM_ID,
          snapshot_id: snapId,
          task_id: "01900000-0000-7000-8000-000000000102",
          task_url: "/tasks/snap",
          replayed: false,
        },
        202
      );
    }

    if (pathname.includes("/snapshots/") && pathname.endsWith("/delete")) {
      const snapId = pathname.split("/")[8];
      state.snapshots = state.snapshots.filter((s) => s.id !== snapId);
      return fulfillJson(
        route,
        { vm_id: STOPPED_VM_ID, snapshot_id: snapId, task_id: "01900000-0000-7000-8000-000000000103", task_url: "/tasks/snap-del", replayed: false },
        202
      );
    }

    if (pathname.includes("/snapshots/") && pathname.endsWith("/revert")) {
      const snapId = pathname.split("/")[8];
      return fulfillJson(
        route,
        { vm_id: STOPPED_VM_ID, snapshot_id: snapId, task_id: "01900000-0000-7000-8000-000000000104", task_url: "/tasks/snap-rev", replayed: false },
        202
      );
    }

    if (pathname.endsWith("/backups")) {
      const payload = request.postDataJSON() as Record<string, unknown>;
      const backupId = "01900000-0000-7000-8000-000000000201";
      state.backups.push({
        id: backupId,
        vm_id: STOPPED_VM_ID,
        node_id: NODE_ID,
        schedule_id: null,
        name: String(payload.name),
        state: "READY",
        size_bytes: 1024 ** 3,
        checksums: { "root.qcow2": "c".repeat(64) },
        error: null,
        created_at_unix_ms: Date.now(),
        completed_at_unix_ms: Date.now(),
      });
      return fulfillJson(
        route,
        { vm_id: STOPPED_VM_ID, backup_id: backupId, task_id: "01900000-0000-7000-8000-000000000202", task_url: "/tasks/bak", replayed: false },
        202
      );
    }

    if (pathname.includes("/backups/") && pathname.endsWith("/delete")) {
      const backupId = pathname.split("/")[8];
      state.backups = state.backups.filter((b) => b.id !== backupId);
      return fulfillJson(
        route,
        { vm_id: STOPPED_VM_ID, backup_id: backupId, task_id: "01900000-0000-7000-8000-000000000203", task_url: "/tasks/bak-del", replayed: false },
        202
      );
    }

    if (pathname.includes("/backups/") && pathname.endsWith("/restore")) {
      const backupId = pathname.split("/")[8];
      return fulfillJson(
        route,
        { vm_id: STOPPED_VM_ID, backup_id: backupId, task_id: "01900000-0000-7000-8000-000000000204", task_url: "/tasks/bak-res", replayed: false },
        202
      );
    }

    if (pathname.endsWith("/actions") || pathname.endsWith("/force-reboot") || pathname.endsWith("/iso/attach")) {
      const vmId = pathname.split("/")[6];
      const vm = state.vms.find((item) => item.id === vmId);
      if (!vm) return fulfillJson(route, { detail: "VM not found" }, 404);
      const body = request.postDataJSON() as Record<string, unknown>;
      if (pathname.endsWith("/iso/attach")) {
        vm.iso_image_id = body.iso_image_id;
      } else {
        const running = body.operation !== "shutdown";
        vm.observed_state = running ? "running" : "stopped";
        vm.desired_power = vm.observed_state;
      }
      vm.generation = Number(vm.generation) + 1;
      return fulfillJson(route, { vm_id: vmId, task_id: "01900000-0000-7000-8000-000000000311", task_url: "/tasks/power", replayed: false }, 202);
    }

    if (pathname.endsWith("/force-stop") || pathname.endsWith("/delete")) {
      if (pathname.endsWith("/delete")) {
        const vm = state.vms.find((item) => item.id === STOPPED_VM_ID);
        if (vm) vm.deleted_at_unix_ms = Date.now();
      }
      return fulfillJson(
        route,
        { vm_id: STOPPED_VM_ID, task_id: "01900000-0000-7000-8000-000000000301", task_url: "/tasks/mgmt", replayed: false },
        202
      );
    }

    if (pathname.endsWith("/console")) {
      state.consoleGrantCount += 1;
      const sessionId = `01900000-0000-7000-8000-${String(state.consoleGrantCount).padStart(12, "0")}`;
      const protocol = url.searchParams.get("protocol") ?? "vnc";
      return fulfillJson(route, {
        session_id: sessionId,
        protocol,
        stream_path: `/api/v1/projects/${PROJECT_ID}/console-sessions/${sessionId}/stream`,
        connect_within_seconds: 30,
        max_seconds: 600,
      });
    }

    if (pathname.includes("/tasks/") && pathname.endsWith("/retry")) {
      const task = state.tasks.find((t) => t.id === HELD_TASK_ID);
      if (task) {
        task.requires_operator = false;
        task.status = "PENDING";
      }
      return fulfillJson(
        route,
        { vm_id: STOPPED_VM_ID, task_id: "01900000-0000-7000-8000-000000000401", task_url: "/tasks/retry", replayed: false },
        202
      );
    }

    return fulfillJson(route, { ok: true }, 200);
  });
}
