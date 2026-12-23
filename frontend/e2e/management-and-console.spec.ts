import { expect, test } from "@playwright/test";
import { createInitialMockState, HELD_TASK_ID, installMockControlPlane, openSection, PROJECT_ID, RUNNING_VM_ID, STOPPED_VM_ID, submitMutation } from "./fixtures";

test("manages stopped VM: snapshots, backups, configure idempotent retry, force-stop, and delete", async ({ page }) => {
  const state = createInitialMockState();
  state.configureFailOnce = true;
  await installMockControlPlane(page, state);

  const pageErrors: string[] = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));

  await page.goto("/");
  await page.getByRole("navigation", { name: "Sections" }).getByRole("button", { name: /^Workloads/ }).click();

  const stoppedRow = page.getByRole("row", { name: /app-stopped/ });
  await stoppedRow.getByRole("button", { name: "Manage" }).click();
  await page.getByRole("menuitem", { name: "Snapshots" }).click();
  await page.locator("#snap-name").fill("pre-upgrade");
  await page.getByRole("button", { name: "Take snapshot" }).click();
  await expect(page.getByRole("dialog").getByText("pre-upgrade", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Revert" }).click();
  await page.getByPlaceholder("pre-upgrade", { exact: true }).fill("pre-upgrade");
  await page.getByRole("button", { name: "Confirm revert" }).click();
  await page.getByRole("button", { name: "Close" }).click();

  await stoppedRow.getByRole("button", { name: "Manage" }).click();
  await page.getByRole("menuitem", { name: "Backups & schedules" }).click();
  await page.locator("#backup-name").fill("nightly-e2e");
  await page.getByRole("button", { name: "Export backup" }).click();
  await expect(page.getByRole("dialog").getByText("nightly-e2e", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Close" }).click();

  await stoppedRow.getByRole("button", { name: "Manage" }).click();
  await page.getByRole("menuitem", { name: "Configure hardware" }).click();
  await page.locator("#cfg-vcpus").fill("4");
  await page.locator("#cfg-memory").fill("4096");
  const applyButton = page.getByRole("button", { name: "Apply configuration" });
  await applyButton.click();
  await expect(page.getByRole("dialog").getByText("Transient configure backend error")).toBeVisible();
  await applyButton.click();
  await expect(page.getByText("Gen 5")).toBeVisible();

  const configureCalls = state.calls.filter(
    (call) => call.method === "POST" && call.pathname === `/api/v1/projects/${PROJECT_ID}/vms/${STOPPED_VM_ID}/configure`
  );
  expect(configureCalls).toHaveLength(2);
  expect(configureCalls[0].headers["idempotency-key"]).toBe(configureCalls[1].headers["idempotency-key"]);
  await page.getByRole("button", { name: "Close" }).click();

  await stoppedRow.getByRole("button", { name: "Manage" }).click();
  await page.getByRole("menuitem", { name: "Force stop & delete" }).click();
  const forceStopBtn = page.getByRole("button", { name: "Force stop" });
  await expect(forceStopBtn).toBeDisabled();
  await page.locator("#force-stop-reason").fill("unresponsive guest");
  await submitMutation(page, forceStopBtn, `/api/v1/projects/${PROJECT_ID}/vms/${STOPPED_VM_ID}/force-stop`);

  const deleteBtn = page.getByRole("button", { name: "Delete VM" });
  await expect(deleteBtn).toBeDisabled();
  await page.locator("#delete-vm-confirm").fill("wrong-name");
  await expect(deleteBtn).toBeDisabled();
  await page.locator("#delete-vm-confirm").fill("app-stopped");
  await submitMutation(page, deleteBtn, `/api/v1/projects/${PROJECT_ID}/vms/${STOPPED_VM_ID}/delete`);

  const deleteCall = state.calls.find(
    (call) => call.method === "POST" && call.pathname === `/api/v1/projects/${PROJECT_ID}/vms/${STOPPED_VM_ID}/delete`
  );
  expect(deleteCall?.body).toMatchObject({ confirmation_name: "app-stopped", disks: "retain" });
  expect(pageErrors).toEqual([]);
});

test("opens serial console over WebSocket, sends command, disconnects, and requests fresh grant on reconnect", async ({
  page,
}) => {
  const state = createInitialMockState();
  await installMockControlPlane(page, state);

  await page.goto("/");
  await page.getByRole("navigation", { name: "Sections" }).getByRole("button", { name: /^Workloads/ }).click();

  const runningRow = page.getByRole("row", { name: /db-running/ });
  await runningRow.getByRole("button", { name: "Console" }).click();

  await page.getByRole("combobox", { name: "Console protocol" }).click();
  await page.getByRole("option", { name: "Serial ttyS0" }).click();
  await page.getByRole("button", { name: "Connect SERIAL" }).click();
  await expect(page.getByText("Connected", { exact: true })).toBeVisible();

  await page.getByPlaceholder("Send command to ttyS0…").fill("uname -a");
  await page.getByRole("button", { name: "Send line" }).click();
  await expect(page.getByText(/echo: uname -a/)).toBeVisible();

  await page.getByRole("button", { name: "Disconnect" }).click();
  await page.getByRole("button", { name: "Connect SERIAL" }).click();
  await expect(page.getByText("Connected", { exact: true })).toBeVisible();

  const grantCalls = state.calls.filter(
    (call) => call.method === "POST" && call.pathname === `/api/v1/projects/${PROJECT_ID}/vms/${RUNNING_VM_ID}/console`
  );
  expect(grantCalls).toHaveLength(2);
  expect(grantCalls[0].search).toBe("?protocol=serial");
  expect(state.serialSent).toEqual(["uname -a\n"]);
});

test("recovers a held task from Durable tasks section", async ({ page }) => {
  const state = createInitialMockState();
  await installMockControlPlane(page, state);

  await page.goto("/");
  await openSection(page, "Durable tasks");
  await expect(page.getByText("Attention needed (1)")).toBeVisible();
  await page.getByRole("button", { name: "Retry" }).click();
  await page.locator("#retry-reason").fill("verified host back online");
  await submitMutation(page, page.getByRole("button", { name: "Retry task" }), `/api/v1/projects/${PROJECT_ID}/tasks/${HELD_TASK_ID}/retry`);

  const retryCall = state.calls.find(
    (call) => call.method === "POST" && call.pathname === `/api/v1/projects/${PROJECT_ID}/tasks/${HELD_TASK_ID}/retry`
  );
  expect(retryCall?.body).toMatchObject({ reason: "verified host back online" });
});


test("guest agent inspection shows backend refusals and recovers on retry", async ({ page }) => {
  const state = createInitialMockState();
  await installMockControlPlane(page, state);

  const detail = "QEMU Guest Agent is not configured for this VM. Check the guest agent channel.";
  let failure: string | null = detail;
  let inspections = 0;
  await page.route(`**/api/v1/projects/${PROJECT_ID}/vms/${RUNNING_VM_ID}/guest-agent`, async (route) => {
    inspections += 1;
    if (failure) {
      await route.fulfill({ status: 409, json: { detail: failure } });
      return;
    }
    await route.fulfill({ json: { hostname: "guest-e2e", interfaces: [], filesystems: [] } });
  });

  await page.goto("/");
  await page.getByRole("navigation", { name: "Sections" }).getByRole("button", { name: /^Workloads/ }).click();
  await page.getByRole("row", { name: /db-running/ }).getByRole("button", { name: "Manage" }).click();
  await page.getByRole("menuitem", { name: "Guest agent & devices" }).click();

  const dialog = page.getByRole("dialog");
  const inspect = dialog.getByRole("button", { name: "Inspect guest" });
  await expect(inspect).toBeEnabled();
  expect(inspections).toBe(0);
  await inspect.click();
  await expect(dialog.getByRole("alert").filter({ hasText: detail })).toBeVisible();
  expect(inspections).toBe(1);

  failure = null;
  await inspect.click();
  await expect(dialog.getByText("guest-e2e", { exact: true })).toBeVisible();
  await expect(dialog.getByText(detail, { exact: true })).toHaveCount(0);

  failure = "Guest agent temporarily unavailable";
  await inspect.click();
  await expect(dialog.getByRole("alert").filter({ hasText: failure })).toBeVisible();
  await expect(dialog.getByText("guest-e2e", { exact: true })).toHaveCount(0);
  expect(inspections).toBe(3);
});


test("opens stopped console, attaches boot ISO, starts and reboots VM", async ({ page }) => {
  const state = createInitialMockState();
  const isoId = "01900000-0000-7000-8000-000000000599";
  state.isos.push({ id: isoId, name: "installer.iso", size_bytes: 1024, state: "READY" });
  await installMockControlPlane(page, state);
  await page.goto("/");
  await openSection(page, "Workloads");
  await page.getByRole("row", { name: /app-stopped/ }).getByRole("button", { name: "Console" }).click();
  const dialog = page.getByRole("dialog", { name: /Console.*app-stopped/ });
  await expect(dialog.getByRole("button", { name: "Connect VNC" })).toBeDisabled();
  await expect(dialog.getByRole("button", { name: "Send Ctrl+Alt+Del" })).toBeDisabled();
  await expect(dialog.getByRole("button", { name: "Virtual keyboard" })).toBeDisabled();
  await dialog.getByRole("combobox", { name: "No ISO mounted" }).click();
  await page.getByText(/installer.iso/).click();
  await dialog.getByRole("button", { name: "Apply CD-ROM" }).click();
  await expect.poll(() => state.vms.find((vm) => vm.id === STOPPED_VM_ID)?.iso_image_id).toBe(isoId);
  expect(state.consoleGrantCount).toBe(0);
  await dialog.getByRole("button", { name: "Start", exact: true }).click();
  await expect(dialog.getByRole("button", { name: "Connect VNC" })).toBeEnabled();
  await dialog.getByRole("button", { name: "Reboot", exact: true }).click();
  await expect.poll(() => state.calls.filter((call) => call.pathname.endsWith("/actions"))).toHaveLength(2);
  await dialog.getByRole("button", { name: "Force reboot", exact: true }).click();
  await page.getByRole("textbox", { name: "Reason for forced reboot" }).fill("boot process stuck");
  await page.getByRole("alertdialog").getByRole("button", { name: "Force reboot", exact: true }).click();
  await expect.poll(() => state.calls.find((call) => call.pathname.endsWith("/force-reboot"))?.body).toMatchObject({ reason: "boot process stuck" });
});


test("sends Ctrl+Alt+Del and custom modifier combinations to VNC", async ({ page }) => {
  const state = createInitialMockState();
  await installMockControlPlane(page, state);
  const sentKeys: { symbol: number; down: boolean }[] = [];
  await page.routeWebSocket(/\/api\/v1\/projects\/.*\/console-sessions\/.*\/stream/, (socket) => {
    let stage = 0;
    setTimeout(() => socket.send(Buffer.from("RFB 003.008\n")), 30);
    socket.onMessage((message) => {
      const bytes = Buffer.from(message);
      if (stage === 0) {
        stage = 1;
        socket.send(Buffer.from([1, 1]));
      } else if (stage === 1) {
        stage = 2;
        socket.send(Buffer.alloc(4));
      } else if (stage === 2) {
        stage = 3;
        const name = Buffer.from("VNC test");
        const init = Buffer.alloc(24 + name.length);
        init.writeUInt16BE(640, 0);
        init.writeUInt16BE(480, 2);
        init[4] = 32;
        init[5] = 24;
        init[7] = 1;
        init.writeUInt16BE(255, 8);
        init.writeUInt16BE(255, 10);
        init.writeUInt16BE(255, 12);
        init[14] = 16;
        init[15] = 8;
        init.writeUInt32BE(name.length, 20);
        name.copy(init, 24);
        socket.send(init);
      } else if (bytes.length === 8 && bytes[0] === 4) {
        sentKeys.push({ symbol: bytes.readUInt32BE(4), down: bytes[1] === 1 });
      }
    });
  });
  await page.goto("/");
  // noVNC checks the immediate prototype; Playwright's intercepted socket inherits its methods.
  await page.evaluate(() => {
    const prototype = WebSocket.prototype;
    for (let parent = Object.getPrototypeOf(prototype); parent; parent = Object.getPrototypeOf(parent)) {
      for (const [name, descriptor] of Object.entries(Object.getOwnPropertyDescriptors(parent))) {
        if (name !== "constructor" && !Object.hasOwn(prototype, name)) Object.defineProperty(prototype, name, descriptor);
      }
    }
  });
  await openSection(page, "Workloads");
  await page.getByRole("row", { name: /db-running/ }).getByRole("button", { name: "Console" }).click();
  await page.getByRole("button", { name: "Connect VNC" }).click();
  await expect(page.getByText("Connected", { exact: true })).toBeVisible();

  const vm = state.vms.find((item) => item.id === RUNNING_VM_ID);
  expect(vm).toBeDefined();
  if (!vm) throw new Error("Missing test VM");
  vm.stale = true;
  await page.getByRole("button", { name: "Reboot", exact: true }).click();
  await expect(page.locator("tr").filter({ hasText: "db-running" }).getByText("Stale", { exact: true })).toBeVisible();
  await expect(page.getByText("Connected", { exact: true })).toBeVisible();
  expect(state.consoleGrantCount).toBe(1);

  await page.getByRole("button", { name: "Send Ctrl+Alt+Del" }).click();
  await expect.poll(() => sentKeys).toEqual([
    { symbol: 0xffe3, down: true }, { symbol: 0xffe9, down: true }, { symbol: 0xffff, down: true },
    { symbol: 0xffff, down: false }, { symbol: 0xffe9, down: false }, { symbol: 0xffe3, down: false },
  ]);
  await page.getByRole("button", { name: "Virtual keyboard" }).click();
  const keyboard = page.getByRole("dialog", { name: "Virtual keyboard" });
  await keyboard.getByRole("button", { name: "Ctrl", exact: true }).click();
  await keyboard.getByRole("button", { name: "Alt", exact: true }).click();
  await keyboard.getByRole("button", { name: "F2", exact: true }).click();
  await expect.poll(() => sentKeys.slice(6)).toEqual([
    { symbol: 0xffe3, down: true }, { symbol: 0xffe9, down: true }, { symbol: 0xffbf, down: true },
    { symbol: 0xffbf, down: false }, { symbol: 0xffe9, down: false }, { symbol: 0xffe3, down: false },
  ]);
});
