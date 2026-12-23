import fs from "node:fs";
import { defineConfig } from "@playwright/test";

const port = Number(process.env.E2E_PORT ?? "4173");
const liveUrl = process.env.VIRTBYTE_BASE_URL;
const chromiumPath = process.env.CHROMIUM_PATH ?? "/usr/bin/chromium-browser";

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: true,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 1 : 0,
  reporter: "list",
  timeout: 30_000,
  use: {
    baseURL: liveUrl ?? `http://127.0.0.1:${port}`,
    trace: "on-first-retry",
    launchOptions: fs.existsSync(chromiumPath) ? { executablePath: chromiumPath } : undefined,
  },
  webServer: liveUrl
    ? undefined
    : {
        command: "node e2e/serve-out.mjs",
        port,
        reuseExistingServer: !process.env.CI,
        timeout: 15_000,
      },
});
