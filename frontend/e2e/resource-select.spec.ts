import { expect, test } from "@playwright/test";
import { createInitialMockState, installMockControlPlane, PROJECT_ID } from "./fixtures";

test("searches and filters VMs across API pages in the resource picker", async ({ page }) => {
  const state = createInitialMockState();
  const stopped = state.vms[0];
  const running = state.vms[1];
  const lateId = "01900000-0000-7000-8000-000000000999";
  const resources = [
    stopped,
    ...Array.from({ length: 105 }, (_, index) => ({
      ...stopped,
      id: `01900000-0000-7000-8000-${String(index + 300).padStart(12, "0")}`,
      name: `batch-${index}`,
      display_name: `batch-${index}`,
    })),
    { ...running, id: lateId, name: "late-worker", display_name: "late-worker", node_name: "kvm-e2e-02" },
  ];
  await installMockControlPlane(page, state);
  await page.route(new RegExp(`/api/v1/projects/${PROJECT_ID}/vms(?:\\?|$)`), async (route) => {
    const url = new URL(route.request().url());
    const after = url.searchParams.get("after");
    const limit = Number(url.searchParams.get("limit") ?? 50);
    const start = after ? resources.findIndex((resource) => resource.id === after) + 1 : 0;
    const items = resources.slice(start, start + limit);
    await route.fulfill({ json: { items, next_after: start + limit < resources.length ? items.at(-1)?.id : null } });
  });

  await page.goto("/");
  await page.getByRole("navigation", { name: "Sections" }).getByRole("button", { name: /^Monitoring & alarms/ }).click();
  const trigger = page.getByRole("combobox", { name: "Choose VM" });
  await trigger.click();
  const picker = page.getByRole("dialog", { name: "Choose VM" });
  await expect(picker.getByRole("button", { name: "Load more" })).toBeVisible();
  await expect(picker.getByRole("option", { name: "late-worker" })).toHaveCount(0);
  await picker.getByRole("button", { name: "Load more" }).click();
  await expect(picker.getByRole("option", { name: "late-worker" })).toBeVisible();

  await picker.getByLabel("Status", { exact: true }).selectOption("running");
  await picker.getByLabel("Host node", { exact: true }).selectOption("kvm-e2e-02");
  await expect(picker.getByRole("option", { name: "app-stopped" })).toHaveCount(0);
  const search = picker.getByPlaceholder("Search by name or ID…");
  await search.fill("no-such-resource");
  await expect(picker.getByText("No matching items")).toBeVisible();
  await search.fill(lateId);
  await expect(picker.getByRole("option", { name: "late-worker" })).toBeVisible();
  await picker.getByRole("option", { name: "late-worker" }).click();
  await expect(picker).toHaveCount(0);
  await expect(trigger).toContainText("late-worker");
  await trigger.click();
  await expect(picker.getByPlaceholder("Search by name or ID…")).toHaveValue("");
  await expect(picker.getByLabel("Status", { exact: true })).toHaveValue("");
});
