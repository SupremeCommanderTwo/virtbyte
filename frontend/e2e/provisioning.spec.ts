import { expect, test } from "@playwright/test";
import {
  createInitialMockState,
  ED25519_TEST_KEY,
  installMockControlPlane,
  NETWORK_ID,
  POOL_ID,
  PROJECT_ID,
  RETAINED_DISK_ID,
  submitMutation,
} from "./fixtures";

test("provisions image-backed VM with data disk, retained disk, cloud-init, and hardware overrides", async ({ page }) => {
  const state = createInitialMockState();
  await installMockControlPlane(page, state);

  const pageErrors: string[] = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));

  await page.goto("/");
  await page.getByRole("navigation", { name: "Sections" }).getByRole("button", { name: /^Workloads/ }).click();
  await page.getByRole("button", { name: "New VM" }).click();

  await page.locator("#vm-name").fill("web-e2e-01");
  await page.getByRole("radio", { name: "READY image" }).click();
  await page.getByRole("combobox").filter({ hasText: "Choose a READY image" }).click();
  await page.getByRole("option", { name: /ubuntu-24\.04/ }).click();
  await page.getByRole("button", { name: "Continue" }).click();

  await page.getByRole("button", { name: "Add disk" }).click();
  await page.getByLabel("Disk 1 size in GiB").fill("5");
  await page.getByText("virtbyte-old-data1.qcow2").click();
  await page.getByRole("combobox").filter({ hasText: "Choose placement pair" }).click();
  await page.getByRole("option", { name: /nvme-pool/ }).click();
  await page.getByRole("button", { name: "Continue" }).click();

  await page.locator("#cloud-init-toggle").check();
  await page.locator("#ci-hostname").fill("web-e2e-01");
  await page.locator("#ci-username").fill("ubuntu");
  await page.locator("#ci-keys").fill(ED25519_TEST_KEY);
  await page.locator("#ci-cidr").fill("10.20.0.15/24");
  await page.locator("#ci-gw").fill("10.20.0.1");
  await page.locator("#ci-dns").fill("1.1.1.1, 8.8.8.8");
  await page.getByRole("button", { name: "Continue" }).click();

  await expect(page.getByText("Review requested configuration")).toBeVisible();
  await expect(page.getByText("web-e2e-01 (ubuntu)")).toBeVisible();
  await expect(page.getByText("1 retained")).toBeVisible();

  await page.getByRole("button", { name: "Create stopped VM" }).click();
  await expect(page.getByText("Durable task created", { exact: true })).toBeVisible();
  await page.getByRole("navigation", { name: "Sections" }).getByRole("button", { name: /^Workloads/ }).click();
  await expect(page.getByRole("button", { name: "web-e2e-01" })).toBeVisible();

  const provisionCall = state.calls.find(
    (call) => call.method === "POST" && call.pathname === `/api/v1/projects/${PROJECT_ID}/provision`
  );
  expect(provisionCall).toBeDefined();
  expect(provisionCall?.headers["x-csrf-token"]).toBe("e2e-csrf-token");
  expect(provisionCall?.headers["idempotency-key"]).toBeTruthy();

  const payload = provisionCall?.body as Record<string, unknown>;
  expect(payload.name).toBe("web-e2e-01");
  expect(payload.storage_pool_id).toBe(POOL_ID);
  expect(payload.network_id).toBe(NETWORK_ID);
  expect(payload.data_disks).toEqual([{ size_gib: 5 }]);
  expect(payload.attached_disk_ids).toEqual([RETAINED_DISK_ID]);
  expect(payload.cloud_init).toMatchObject({
    hostname: "web-e2e-01",
    username: "ubuntu",
    ssh_authorized_keys: [ED25519_TEST_KEY],
    network: {
      dhcp4: false,
      addresses: ["10.20.0.15/24"],
      gateway4: "10.20.0.1",
      nameservers: ["1.1.1.1", "8.8.8.8"],
    },
  });
  expect(pageErrors).toEqual([]);
});

test("uses automatic scheduler endpoint when auto-placement is checked", async ({ page }) => {
  const state = createInitialMockState();
  await installMockControlPlane(page, state);

  await page.goto("/");
  await page.getByRole("navigation", { name: "Sections" }).getByRole("button", { name: /^Workloads/ }).click();
  await page.getByRole("button", { name: "New VM" }).click();

  await page.locator("#vm-name").fill("sched-e2e-01");
  await page.getByRole("button", { name: "Continue" }).click();
  await page.locator("#auto-placement").check();
  await page.getByRole("button", { name: "Continue" }).click();
  await page.getByRole("button", { name: "Continue" }).click();

  await expect(page.getByText("Automatic scheduler")).toBeVisible();
  await submitMutation(page, page.getByRole("button", { name: "Create stopped VM" }), `/api/v1/projects/${PROJECT_ID}/schedule`);

  const scheduleCall = state.calls.find(
    (call) => call.method === "POST" && call.pathname === `/api/v1/projects/${PROJECT_ID}/schedule`
  );
  expect(scheduleCall).toBeDefined();
  const payload = scheduleCall?.body as { candidates?: unknown[] };
  expect(payload.candidates).toEqual([{ storage_pool_id: POOL_ID, network_id: NETWORK_ID }]);
});
