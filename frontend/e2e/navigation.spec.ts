import { expect, test } from "@playwright/test";
import { createInitialMockState, installMockControlPlane, openSection } from "./fixtures";

const ALL_SECTIONS = [
  "Overview",
  "Workloads",
  "Disk images",
  "VM templates",
  "Durable tasks",
  "Project activity",
  "Project disks",
  "ISOs & OVA",
  "Virtual networks",
  "IPAM & floating IPs",
  "Security groups",
  "Monitoring & alarms",
  "Scheduled tasks",
  "VM & host profiles",
  "API tokens",
  "SSH keys",
  "Cloud-init snippets",
  "Backup targets",
  "Metering & showback",
  "Project access & ACLs",
  "Clusters",
  "Cluster HA & DRS",
  "Nodes",
  "Storage pools",
  "Storage policies",
  "Host link bonds",
  "Discovered VMs",
  "Infrastructure events",
  "Users & accounts",
  "Enterprise identity",
  "Control-plane HA",
] as const;

test("renders OIDC sign-in screen when unauthenticated in oidc mode", async ({ page }) => {
  const state = createInitialMockState();
  state.mode = "oidc";
  state.authenticated = false;
  await installMockControlPlane(page, state);

  await page.goto("/");
  await expect(page.getByText("Virtbyte", { exact: true })).toBeVisible();
  const signIn = page.getByRole("link", { name: "Sign in" });
  await expect(signIn).toBeVisible();
  await expect(signIn).toHaveAttribute("href", "/auth/login");
});

test("signs in via local login window, edits own profile via avatar menu, and edits user in Users", async ({ page }) => {
  const state = createInitialMockState();
  state.authenticated = false;
  await installMockControlPlane(page, state);

  await page.goto("/");
  await expect(page.getByText("Sign in to Virtbyte")).toBeVisible();
  await page.locator("#login-username").fill("admin");
  await page.locator("#login-password").fill("admin");
  await page.getByRole("button", { name: "Sign in" }).click();

  await expect(page.getByText("Default").first()).toBeVisible();

  await page.getByRole("button", { name: "Open profile menu" }).click();
  await expect(page.getByText("admin@virtbyte.local")).toBeVisible();
  await page.getByRole("button", { name: "Edit profile" }).click();

  await page.locator("#prof-display").fill("Alex Updated");
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByRole("button", { name: "Open profile menu" }).getByText("Alex Updated")).toBeVisible();

  const nav = page.getByRole("navigation", { name: "Sections" });
  await nav.getByRole("button", { name: /^Users & accounts/ }).click();
  await page.getByRole("button", { name: "Edit" }).first().click();
  await page.locator("#usr-job").fill("Principal Engineer");
  await page.getByRole("button", { name: "Save user" }).click();
  await expect(page.getByText("Principal Engineer")).toBeVisible();
});

test("navigates workspace and platform sections without page or HTTP errors", async ({ page }) => {
  const state = createInitialMockState();
  await installMockControlPlane(page, state);

  const pageErrors: string[] = [];
  const serverErrors: string[] = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));
  page.on("response", (response) => {
    if (response.status() >= 500) {
      serverErrors.push(`${response.status()} ${response.url()}`);
    }
  });

  await page.goto("/");
  await expect(page.getByText("Default").first()).toBeVisible();

  for (const label of ALL_SECTIONS) {
    const button = await openSection(page, label);
    await expect(button).toHaveAttribute("aria-current", "page");
  }

  await expect(page.getByText("backend-e2e-01", { exact: true })).toBeVisible();
  expect(pageErrors).toEqual([]);
  expect(serverErrors).toEqual([]);
});

test("grants and revokes per-object ACLs in Project access & ACLs", async ({ page }) => {
  const state = createInitialMockState();
  await installMockControlPlane(page, state);

  await page.goto("/");
  const nav = page.getByRole("navigation", { name: "Sections" });
  const governance = nav.getByRole("button", { name: "Backups & governance" });
  if ((await governance.getAttribute("aria-expanded")) === "false") await governance.click();
  await openSection(page, "Project access & ACLs");

  await expect(page.getByTestId("effective-project-role")).toHaveText("Platform admin");
  await page.getByRole("button", { name: "Grant object ACL" }).first().click();

  const dialog = page.getByRole("dialog", { name: "Grant object ACL" });
  await expect(dialog).toBeVisible();
  await dialog.getByRole("combobox", { name: "Target user" }).click();
  await page.getByRole("option", { name: /Dana Scully/ }).click();
  await dialog.getByRole("combobox", { name: "Custom role" }).click();
  await page.getByRole("option", { name: "snapshot-operator" }).click();
  await dialog.getByRole("button", { name: "Grant ACL" }).click();

  await expect(page.getByText("Dana Scully")).toBeVisible();
  await expect(page.getByText("snapshot-operator")).toBeVisible();
  await expect(page.getByText("app-stopped")).toBeVisible();

  await page.getByRole("button", { name: /Revoke ACL/ }).click();
  await expect(page.getByText("No object ACL overrides")).toBeVisible();
});

test("enforces operator and viewer RBAC UI gating across signed-in sessions", async ({ page }) => {
  const state = createInitialMockState();
  state.authenticated = false;
  await installMockControlPlane(page, state);

  const authErrors: string[] = [];
  page.on("response", (response) => {
    if (response.status() === 403 || response.status() >= 500) {
      authErrors.push(`${response.status()} ${response.url()}`);
    }
  });

  // The built-in Operator role can provision and operate project VMs, IPAM and security groups.
  await page.goto("/");
  await page.locator("#login-username").fill("operator");
  await page.locator("#login-password").fill("operator");
  await page.getByRole("button", { name: "Sign in" }).click();

  await expect(page.getByText("Local · Operator")).toBeVisible();
  const nav = page.getByRole("navigation", { name: "Sections" });
  await expect(nav.getByRole("button", { name: /^Users & accounts/ })).toHaveCount(0);

  await nav.getByRole("button", { name: /^Workloads/ }).click();
  await expect(page.getByText("Operator · All")).toBeVisible();
  await expect(page.getByRole("button", { name: "New VM" })).toBeVisible();
  await expect(page.getByRole("row", { name: /app-stopped/ }).getByRole("button", { name: "Start", exact: true })).toBeEnabled();
  await expect(page.getByRole("row", { name: /db-running/ }).getByRole("button", { name: "Stop", exact: true })).toBeEnabled();
  await expect(page.getByRole("row", { name: /db-running/ }).getByRole("button", { name: "Console", exact: true })).toBeEnabled();

  await nav.getByRole("button", { name: /^IPAM & floating IPs/ }).click();
  await expect(page.getByRole("button", { name: "Reserve IP" })).toBeVisible();

  await nav.getByRole("button", { name: /^Security groups/ }).click();
  await expect(page.getByRole("button", { name: "Create group" })).toBeVisible();

  // Sign out and sign in as viewer (auditor)
  await page.getByRole("button", { name: "Open profile menu" }).click();
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByText("Sign in to Virtbyte")).toBeVisible();

  await page.locator("#login-username").fill("auditor");
  await page.locator("#login-password").fill("auditor");
  await page.getByRole("button", { name: "Sign in" }).click();

  await expect(page.getByText("Local · Viewer")).toBeVisible();
  await nav.getByRole("button", { name: /^Workloads/ }).click();
  await expect(page.getByText("Viewer · All")).toBeVisible();
  await expect(page.getByRole("button", { name: "New VM" })).toHaveCount(0);
  await expect(page.getByRole("row", { name: /app-stopped/ }).getByRole("button", { name: "Start", exact: true })).toBeDisabled();
  await expect(page.getByRole("row", { name: /db-running/ }).getByRole("button", { name: "Stop", exact: true })).toBeDisabled();
  await expect(page.getByRole("row", { name: /db-running/ }).getByRole("button", { name: "Console", exact: true })).toBeDisabled();

  await nav.getByRole("button", { name: /^IPAM & floating IPs/ }).click();
  await expect(page.getByRole("button", { name: "Reserve IP" })).toHaveCount(0);

  await nav.getByRole("button", { name: /^Security groups/ }).click();
  await expect(page.getByRole("button", { name: "Create group" })).toHaveCount(0);

  await openSection(page, "Project access & ACLs");
  await expect(page.getByTestId("effective-project-role")).toHaveText("Viewer");
  await expect(page.getByRole("button", { name: "Grant object ACL" })).toHaveCount(0);

  expect(authErrors).toEqual([]);
});

test("redirects signed-in user to login window on 401 authentication required", async ({ page }) => {
  const state = createInitialMockState();
  await installMockControlPlane(page, state);

  await page.goto("/");
  await expect(page.getByText("Default").first()).toBeVisible();

  // Simulate session expiry on the backend: next API request returns 401 "authentication required".
  state.authenticated = false;
  await page.getByRole("button", { name: "Refresh" }).click();

  await expect(page.getByText("Sign in to Virtbyte")).toBeVisible();
  await expect(page.getByText("Authentication required. Please sign in again.")).toBeVisible();

  // Wrong credentials on login screen stay on LoginWindow with invalid credentials error.
  await page.locator("#login-username").fill("admin");
  await page.locator("#login-password").fill("wrong");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByText("Invalid username or password.")).toBeVisible();

  // Signing back in restores the shell cleanly.
  await page.locator("#login-password").fill("admin");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByText("Default").first()).toBeVisible();
});


test("shows inventory errors and retries without reporting an empty inventory", async ({ page }) => {
  const state = createInitialMockState();
  await installMockControlPlane(page, state);
  let unavailable = true;
  await page.route(/\/api\/v1\/projects\/[^/]+\/vms(?:\?.*)?$/, async (route) => {
    if (unavailable) {
      await route.fulfill({ status: 503, json: { detail: "Inventory temporarily unavailable" } });
      return;
    }
    await route.fallback();
  });
  await page.goto("/");
  await openSection(page, "Workloads");
  const error = page.getByRole("alert").filter({ hasText: "Inventory temporarily unavailable" });
  await expect(error).toBeVisible();
  unavailable = false;
  await error.getByRole("button", { name: "Retry" }).click();
  await expect(page.getByRole("row", { name: /app-stopped/ })).toBeVisible();
  await expect(error).toHaveCount(0);
});

test("uses VM state and object permissions for console and power controls", async ({ page }) => {
  const state = createInitialMockState();
  state.currentUsername = "auditor";
  const auditor = state.users.find((user) => user.username === "auditor")!;
  const vm = state.vms[0];
  vm.observed_state = "paused";
  state.acls.push({ resource_kind: "vm", resource_id: vm.id, subject_user_id: auditor.id, permissions: ["vm.console", "vm.operate"], role_id: null });
  await installMockControlPlane(page, state);
  await page.goto("/");
  await openSection(page, "Workloads");
  const row = page.getByRole("row", { name: /app-stopped/ });
  await expect(row.getByRole("button", { name: "Console", exact: true })).toBeEnabled();
  await expect(row.getByRole("button", { name: "Start", exact: true })).toBeDisabled();
  await expect(page.getByRole("row", { name: /db-running/ }).getByRole("button", { name: "Console", exact: true })).toBeDisabled();
});


test("shows invalid HA responses and recovers after retry", async ({ page }) => {
  await installMockControlPlane(page, createInitialMockState());
  let invalid = true;
  await page.route("**/api/v1/cluster/ha", async (route) => {
    if (invalid) {
      await route.fulfill({ json: { active_replicas: 1, leader_id: "replica-1", replicas: [] } });
      return;
    }
    await route.fallback();
  });
  await page.goto("/");
  await openSection(page, "Control-plane HA");
  const error = page.getByRole("alert").filter({ hasText: "Invalid control-plane HA status response" });
  await expect(error).toBeVisible();
  invalid = false;
  await error.getByRole("button", { name: "Retry" }).click();
  await expect(page.getByText("backend-e2e-01", { exact: true })).toBeVisible();
  await expect(error).toHaveCount(0);
});
