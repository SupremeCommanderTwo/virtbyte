import { expect, test } from "@playwright/test";
import { CLUSTER_ID, createInitialMockState, installMockControlPlane, NODE_ID, POOL_UUID, PROJECT_ID, submitMutation } from "./fixtures";

test("uploads ISO into active libvirt pool without backend directory and performs volume clone/resize/wipe", async ({
  page,
}) => {
  const pageErrors: string[] = [];
  page.on("pageerror", (err) => pageErrors.push(err.message));
  const state = createInitialMockState();
  await installMockControlPlane(page, state);

  await page.goto("/isos");
  expect(pageErrors).toEqual([]);

  await expect(page.getByText("No storage available for images and ISOs")).toHaveCount(0);

  await page.getByRole("button", { name: "Upload ISO" }).click();
  await page.locator("#iso-name").fill("alpine-virt.iso");
  await page.locator('input[type="file"]').setInputFiles({
    name: "alpine-virt.iso",
    mimeType: "application/octet-stream",
    buffer: Buffer.from("ISO-POOL-E2E-CONTENT"),
  });
  await submitMutation(page, page.getByRole("dialog").getByRole("button", { name: "Upload ISO" }), `/api/v1/projects/${PROJECT_ID}/storage/isos`);

  await expect(page.getByText("alpine-virt.iso").first()).toBeVisible();
  const reserveCall = state.calls.find((c) => c.method === "POST" && c.pathname.endsWith("/storage/isos"));
  expect(reserveCall?.body).toMatchObject({
    name: "alpine-virt.iso",
    node_id: NODE_ID,
    pool_uuid: POOL_UUID,
  });

  await page.goto("/storage");
  await page.getByRole("button", { name: "Volumes" }).first().click();

  const sheet = page.getByRole("dialog");
  await expect(sheet.getByText("ubuntu-base.qcow2")).toBeVisible();

  await sheet.getByRole("button", { name: "Clone" }).first().click();
  await page.locator("#clone-target-name").fill("ubuntu-e2e-clone.qcow2");
  await page.getByRole("dialog").last().getByRole("button", { name: "Clone" }).click();
  await expect(sheet.getByText("ubuntu-e2e-clone.qcow2")).toBeVisible();

  await sheet.getByRole("button", { name: "Resize" }).nth(1).click();
  await page.locator("#resize-gib").fill("25");
  await submitMutation(page, page.getByRole("dialog").last().getByRole("button", { name: "Resize" }), `/api/v1/storage/pools/${NODE_ID}/${POOL_UUID}/volumes/ubuntu-e2e-clone.qcow2`, "PATCH");

  await sheet.getByRole("button", { name: "Wipe & delete" }).nth(1).click();
  await expect(sheet.getByText("ubuntu-e2e-clone.qcow2")).toHaveCount(0);

  const wipeCall = state.calls.find(
    (c) => c.method === "DELETE" && c.pathname.endsWith("/ubuntu-e2e-clone.qcow2") && c.search.includes("wipe=true")
  );
  expect(wipeCall).toBeDefined();

  await sheet.getByRole("button", { name: "Close" }).click();
  await page.getByRole("button", { name: "Add pool" }).click();
  const addDialog = page.getByRole("dialog");
  await addDialog.getByText("Share across cluster (NFSv3 / NFSv4.x)").click();
  await addDialog.locator("#pool-name").fill("cluster-nfs");
  await addDialog.locator("#pool-src-host").fill("10.0.0.99");
  await addDialog.locator("#pool-src-path").fill("/exports/virtbyte");
  await submitMutation(page, addDialog.getByRole("button", { name: "Create pool" }), "/api/v1/storage/pools");

  const createPoolCall = state.calls.find((c) => c.method === "POST" && c.pathname === "/api/v1/storage/pools");
  expect(createPoolCall?.body).toMatchObject({
    shared: true,
    cluster_id: CLUSTER_ID,
    pool_type: "netfs",
    name: "cluster-nfs",
    source_host: "10.0.0.99",
    source_path: "/exports/virtbyte",
  });
});

test("supports ISO URL pull, stateless OVA pool import, datastore URL pull, and CoW linked clone option", async ({
  page,
}) => {
  const pageErrors: string[] = [];
  page.on("pageerror", (err) => pageErrors.push(err.message));
  const state = createInitialMockState();
  await installMockControlPlane(page, state);

  await page.goto("/isos");
  await page.getByRole("button", { name: "Upload ISO" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Pull from URL" }).click();
  await page.locator("#iso-name").fill("ubuntu-net.iso");
  await page.locator("#iso-source-url").fill("https://releases.example.org/ubuntu-net.iso");
  await page.getByRole("dialog").getByRole("button", { name: "Pull ISO into pool" }).click();

  await expect(page.getByText("ubuntu-net.iso").first()).toBeVisible();
  const pullIsoCall = state.calls.find(
    (c) => c.method === "POST" && c.pathname.endsWith("/storage/isos/pull-url")
  );
  expect(pullIsoCall?.body).toMatchObject({
    name: "ubuntu-net.iso",
    source_url: "https://releases.example.org/ubuntu-net.iso",
    node_id: NODE_ID,
    pool_uuid: POOL_UUID,
  });

  await page.getByRole("button", { name: "Import OVA" }).click();
  const ovaDialog = page.getByRole("dialog");
  await expect(ovaDialog.getByText("No storage available for images and ISOs")).toHaveCount(0);
  await ovaDialog.locator('input[type="file"]').setInputFiles({
    name: "appliance.ova",
    mimeType: "application/octet-stream",
    buffer: Buffer.from("OVA-MOCK-BYTES"),
  });
  await submitMutation(page, ovaDialog.getByRole("button", { name: "Import OVA" }), `/api/v1/projects/${PROJECT_ID}/storage/ova/import`);
  const ovaCall = state.calls.find((c) => c.method === "POST" && c.pathname.endsWith("/storage/ova/import"));
  expect(ovaCall?.search).toContain(`node_id=${NODE_ID}`);
  expect(ovaCall?.search).toContain(`pool_uuid=${POOL_UUID}`);

  await page.goto("/storage");
  await page.getByRole("button", { name: "Volumes" }).first().click();
  const sheet = page.getByRole("dialog");
  await sheet.locator("#vol-pull-url").fill("https://mirror.example.org/alpine.qcow2");
  await sheet.locator("#vol-pull-name").fill("alpine-pulled.qcow2");
  await sheet.getByRole("button", { name: "Pull from URL" }).click();
  await expect(sheet.getByText("alpine-pulled.qcow2")).toBeVisible();
  await sheet.getByRole("button", { name: "Close" }).click();

  await page.goto("/workloads");
  await page.getByRole("button", { name: "New VM" }).click();
  await page.locator("#vm-name").fill("linked-e2e-vm");
  await page.getByRole("radio", { name: "READY image" }).click();
  await page.getByRole("combobox").filter({ hasText: "Choose a READY image" }).click();
  await page.getByRole("option", { name: /ubuntu-24\.04/ }).click();
  await page.getByRole("button", { name: "Continue" }).click();

  const cowCheckbox = page.locator("#vm-linked-clone");
  await expect(cowCheckbox).toBeVisible();
  await cowCheckbox.click();
  await page.getByRole("combobox").filter({ hasText: "Choose placement pair" }).click();
  await page.getByRole("option", { name: /nvme-pool/ }).click();
  await page.getByRole("button", { name: "Continue" }).click();
  await page.getByRole("button", { name: "Continue" }).click();
  await submitMutation(page, page.getByRole("button", { name: "Create stopped VM" }), `/api/v1/projects/${PROJECT_ID}/provision`);

  const provCall = state.calls.find(
    (c) => c.method === "POST" && (c.pathname.endsWith("/provision") || c.pathname.endsWith("/schedule"))
  );
  expect(provCall?.body).toMatchObject({ name: "linked-e2e-vm", linked_clone: true });
  expect(pageErrors).toEqual([]);
});
