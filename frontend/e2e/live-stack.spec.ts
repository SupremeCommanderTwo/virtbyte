import { expect, test } from "@playwright/test";

const liveUrl = process.env.VIRTBYTE_BASE_URL;

test.describe("live backend + real libvirtd stack", () => {
  test.skip(!liveUrl, "Set VIRTBYTE_BASE_URL (or run uv run python tools/live_browser_e2e.py) for live-stack E2E.");

  test("discovers live node, provisions VM through UI onto real libvirtd, and deletes it", async ({ page }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (error) => pageErrors.push(error.message));

    await page.goto("/");
    await expect(page.getByText("Default").first()).toBeVisible();

    const nav = page.getByRole("navigation", { name: "Sections" });
    await nav.getByRole("button", { name: /^Nodes/ }).click();
    await expect(page.getByText("live-kvm").first()).toBeVisible();
    await expect(page.getByText("Online").first()).toBeVisible();

    await nav.getByRole("button", { name: /^Workloads/ }).click();
    await page.getByRole("button", { name: "New VM" }).click();
    await page.locator("#vm-name").fill("ui-live-vm");
    await page.getByRole("button", { name: "1 vCPU" }).click();
    await page.getByRole("button", { name: "512 MiB" }).click();
    await page.getByRole("button", { name: "Continue" }).click();

    await page.locator("#vm-disk").fill("1");
    await page.getByRole("combobox").filter({ hasText: "Choose placement pair" }).click();
    await page.getByRole("option", { name: /images/ }).click();
    await page.getByRole("button", { name: "Continue" }).click();
    await page.getByRole("button", { name: "Continue" }).click();

    await page.getByRole("button", { name: "Create stopped VM" }).click();
    await expect(page.getByText("Durable task created", { exact: true })).toBeVisible();

    await nav.getByRole("button", { name: /^Workloads/ }).click();
    const vmRow = page.getByRole("row", { name: /ui-live-vm/ });
    await expect(vmRow).toBeVisible({ timeout: 15_000 });
    await expect(vmRow.getByText("Stopped", { exact: true })).toBeVisible({ timeout: 15_000 });

    await vmRow.getByRole("button", { name: "Manage" }).click();
    await page.getByRole("menuitem", { name: "Force stop & delete" }).click();
    await page.locator("#delete-vm-confirm").fill("ui-live-vm");
    await page.getByRole("button", { name: "Delete VM" }).click();
    await expect(vmRow).toBeHidden({ timeout: 15_000 });

    expect(pageErrors).toEqual([]);
  });
});
