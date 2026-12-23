import { expect, test } from "@playwright/test";
import { createInitialMockState, installMockControlPlane, RUNNING_VM_ID, PROJECT_ID } from "./fixtures";

test("mounts a browser ISO by answering bounded ranges and keeps it attached across panels", async ({ page }) => {
  await installMockControlPlane(page, createInitialMockState());
  const iso = Buffer.from(Array.from({ length: 4096 }, (_, index) => index % 251));
  let response: Buffer | undefined;
  let proof: string | undefined;
  let closed = false;
  await page.routeWebSocket(new RegExp(`/api/v1/projects/${PROJECT_ID}/vms/${RUNNING_VM_ID}/browser-iso`), (socket) => {
    socket.onMessage((frame) => {
      if (typeof frame === "string") {
        proof = frame;
        const request = Buffer.alloc(12);
        request.writeBigUInt64BE(BigInt(512));
        request.writeUInt32BE(1024, 8);
        socket.send(request);
      } else {
        response = frame;
        socket.send(JSON.stringify({ state: "mounted", detail: "" }));
      }
    });
    socket.onClose((code, reason) => {
      closed = true;
      socket.close({ code, reason });
    });
  });
  await page.goto("/");
  const nav = page.getByRole("navigation", { name: "Sections" });
  await nav.getByRole("button", { name: /^Workloads/ }).click();
  const row = page.getByRole("row", { name: /db-running/ });
  await row.getByRole("button", { name: "Console" }).click();
  await page.getByRole("dialog").locator("input[type=file]").setInputFiles({ name: "client.iso", mimeType: "application/x-iso9660-image", buffer: iso });
  await expect(page.getByText("client.iso · Mounted")).toBeVisible();
  expect(proof).toBeTruthy();
  expect(response).toEqual(iso.subarray(512, 1536));

  await page.getByRole("dialog").getByRole("button", { name: "Close" }).click();
  expect(closed).toBe(false);
  await row.getByRole("button", { name: "Manage" }).click();
  await page.getByRole("menuitem", { name: "CD-ROM, disk move & OVA" }).click();
  await expect(page.getByText("client.iso · Mounted")).toBeVisible();
  await expect(page.getByRole("button", { name: "Apply CD-ROM" })).toBeDisabled();
  await page.getByRole("button", { name: "Eject browser ISO" }).click();
  await expect.poll(() => closed).toBe(true);
  await expect(page.getByRole("button", { name: "Mount local ISO" }).and(page.locator("button"))).toBeEnabled();
});
