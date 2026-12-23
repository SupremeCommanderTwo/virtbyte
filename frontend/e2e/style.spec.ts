import { expect, test, type Page, type TestInfo } from "@playwright/test";
import { createInitialMockState, installMockControlPlane } from "./fixtures";

async function screenshot(page: Page, testInfo: TestInfo, name: string) {
  await page.evaluate(async () => { await document.fonts.ready; });
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
  await page.screenshot({ path: testInfo.outputPath(`${name}.png`), animations: "disabled" });
}

for (const appearance of [
  { name: "desktop light", theme: "light", width: 1440, height: 900 },
  { name: "wide dark", theme: "dark", width: 1920, height: 1080 },
  { name: "tablet dark", theme: "dark", width: 768, height: 1024 },
  { name: "mobile light", theme: "light", width: 390, height: 844 },
] as const) {
  test(`operator workspace visual smoke — ${appearance.name}`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width: appearance.width, height: appearance.height });
    await page.addInitScript((theme) => localStorage.setItem("theme", theme), appearance.theme);
    await installMockControlPlane(page, createInitialMockState());
    await page.goto("/");
    await expect(page.getByRole("heading", { name: "Default", exact: true })).toBeVisible();
    await expect(page.locator("html")).toHaveClass(new RegExp(`\\b${appearance.theme}\\b`));
    await screenshot(page, testInfo, "overview");

    for (const section of ["Workloads", "Nodes"] as const) {
      if (appearance.width < 1024) await page.getByRole("button", { name: "Open navigation" }).click();
      await page.getByRole("navigation", { name: "Sections" }).getByRole("button", { name: new RegExp(`^${section}`) }).click();
      await expect(page.getByRole("heading", { name: section, exact: true })).toBeVisible();
      await screenshot(page, testInfo, section.toLowerCase());
    }
  });
}


test("operator dialogs use the shared theme and return focus to their trigger", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await installMockControlPlane(page, createInitialMockState());
  await page.goto("/");
  const nav = page.getByRole("navigation", { name: "Sections" });
  await nav.getByRole("button", { name: /^Monitoring & alarms/ }).click();
  const trigger = page.getByRole("combobox", { name: "Choose VM" });
  await trigger.click();
  await expect(page.getByRole("dialog", { name: "Choose VM" })).toBeVisible();
  await screenshot(page, testInfo, "resource-picker");
  await page.keyboard.press("Escape");
  await expect(trigger).toBeFocused();

  await nav.getByRole("button", { name: /^Workloads/ }).click();
  await page.getByRole("button", { name: "app-stopped", exact: true }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await screenshot(page, testInfo, "vm-detail");
  await page.getByRole("button", { name: "Expand panel up to sidebar" }).click();
  await expect(page.getByRole("button", { name: "Restore panel width" })).toBeVisible();
  await page.getByRole("button", { name: "Restore panel width" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Close" }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);

  await page.getByRole("button", { name: "Adopt existing VM" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await screenshot(page, testInfo, "adopt-vm");
  await page.getByRole("dialog").getByRole("button", { name: "Cancel" }).click();

  await page.getByRole("row", { name: /db-running/ }).getByRole("button", { name: "Stop", exact: true }).click();
  await expect(page.getByRole("alertdialog")).toBeVisible();
  await screenshot(page, testInfo, "shutdown-confirmation");
  await page.getByRole("alertdialog").getByRole("button", { name: "Cancel" }).click();

  await page.getByRole("row", { name: /db-running/ }).getByRole("button", { name: "Console" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await screenshot(page, testInfo, "console");
  await page.getByRole("button", { name: "Expand dialog up to sidebar" }).click();
  await expect(page.getByRole("button", { name: "Restore dialog size" })).toBeVisible();
  await page.getByRole("button", { name: "Restore dialog size" }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Close" }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
});

test("operator overlays fit narrow dark-mode viewports", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.addInitScript(() => localStorage.setItem("theme", "dark"));
  await installMockControlPlane(page, createInitialMockState());
  await page.goto("/");
  await page.getByRole("button", { name: "Open navigation" }).click();
  const nav = page.getByRole("navigation", { name: "Sections" });
  await nav.getByRole("button", { name: /^Monitoring & alarms/ }).click();
  const trigger = page.getByRole("combobox", { name: "Choose VM" });
  await trigger.click();
  await expect(page.getByRole("dialog", { name: "Choose VM" })).toBeVisible();
  await screenshot(page, testInfo, "resource-picker-dark-mobile");
  await page.getByRole("dialog").getByRole("button", { name: "Close" }).click();
  await expect(trigger).toBeFocused();

  await page.getByRole("button", { name: "Open navigation" }).click();
  await nav.getByRole("button", { name: /^Workloads/ }).click();
  await page.getByRole("row", { name: /db-running/ }).getByRole("button", { name: "Stop", exact: true }).click();
  await expect(page.getByRole("alertdialog")).toBeVisible();
  await screenshot(page, testInfo, "shutdown-dark-mobile");
  await page.getByRole("alertdialog").getByRole("button", { name: "Cancel" }).click();
  await expect(page.getByRole("alertdialog")).toHaveCount(0);
});

test("sign-in screen uses the operator visual identity", async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const state = createInitialMockState();
  state.authenticated = false;
  await installMockControlPlane(page, state);
  await page.goto("/");
  await expect(page.getByText("Sign in to Virtbyte")).toBeVisible();
  await screenshot(page, testInfo, "login");
});


for (const appearance of [
  { theme: "light", width: 1440, height: 900 },
  { theme: "dark", width: 390, height: 844 },
] as const) {
  test(`notification chrome and placement — ${appearance.theme}`, async ({ page }, testInfo) => {
    await page.setViewportSize({ width: appearance.width, height: appearance.height });
    await page.addInitScript((theme) => localStorage.setItem("theme", theme), appearance.theme);
    await installMockControlPlane(page, createInitialMockState());
    let rejectPower = true;
    await page.route("**/actions", async (route) => {
      if (rejectPower) {
        await route.fulfill({ status: 503, json: { detail: "The node is temporarily unavailable. Retry the power operation once the node reconnects." } });
      } else {
        await route.fallback();
      }
    });
    await page.goto("/");
    if (appearance.width < 1024) await page.getByRole("button", { name: "Open navigation" }).click();
    await page.getByRole("navigation", { name: "Sections" }).getByRole("button", { name: /^Workloads/ }).click();
    const start = page.getByRole("row", { name: /app-stopped/ }).getByRole("button", { name: "Start", exact: true });
    await start.click();
    const error = page.locator('.vb-toast[data-variant="destructive"]');
    await expect(error).toBeVisible();
    await expect(error.getByText("Power operation refused")).toBeVisible();
    await expect(error.getByRole("button", { name: "Copy error message" })).toBeVisible();
    await expect.poll(async () => {
      const bounds = await error.boundingBox();
      return Boolean(bounds && bounds.x >= 0 && bounds.x + bounds.width <= appearance.width && bounds.y + bounds.height <= appearance.height && bounds.y + bounds.height > appearance.height - 32);
    }).toBe(true);
    await screenshot(page, testInfo, "error-notification");
    await error.getByRole("button", { name: "Dismiss notification" }).click();
    await expect(error).toBeHidden();
    rejectPower = false;
    await start.click();
    const notification = page.locator('.vb-toast[data-variant="default"]');
    await expect(notification.getByText("Start requested")).toBeVisible();
    await screenshot(page, testInfo, "status-notification");
  });
}
