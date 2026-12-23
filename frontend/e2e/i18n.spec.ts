import { expect, test } from "@playwright/test";
import { createInitialMockState, installMockControlPlane, submitMutation } from "./fixtures";

test("switches interface language across supported locales and persists preference", async ({ page }) => {
  const state = createInitialMockState();
  await installMockControlPlane(page, state);

  await page.goto("/");
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
  await expect(page.getByRole("navigation", { name: "Sections" }).getByRole("button", { name: /^Workloads/ })).toBeVisible();

  await page.getByRole("button", { name: "Interface language" }).click();
  await submitMutation(page, page.getByRole("menuitem", { name: /Русский/ }), "/api/v1/profile/locale", "PATCH");

  await expect(page.locator("html")).toHaveAttribute("lang", "ru");
  await expect(page.getByRole("navigation", { name: "Sections" }).getByRole("button", { name: /^Виртуальные машины/ })).toBeVisible();
  await expect(page).toHaveTitle(/Обзор · Virtbyte/);

  const localeCalls = state.calls.filter((call) => call.method === "PATCH" && call.pathname === "/api/v1/profile/locale");
  expect(localeCalls.length).toBeGreaterThanOrEqual(1);
  expect(localeCalls[0].body).toEqual({ locale: "ru" });

  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("lang", "ru");
  await expect(page.getByRole("navigation", { name: "Sections" }).getByRole("button", { name: /^Виртуальные машины/ })).toBeVisible();

  await page.getByRole("button", { name: "Язык интерфейса" }).click();
  await page.getByRole("menuitem", { name: /中文/ }).click();
  await expect(page.locator("html")).toHaveAttribute("lang", "zh");
  await expect(page.getByRole("navigation", { name: "Sections" }).getByRole("button", { name: /^工作负载/ })).toBeVisible();

  await page.getByRole("button", { name: "界面语言" }).click();
  await page.getByRole("menuitem", { name: /Deutsch/ }).click();
  await expect(page.locator("html")).toHaveAttribute("lang", "de");

  await page.getByRole("button", { name: "Oberflächensprache" }).click();
  await page.getByRole("menuitem", { name: /Español/ }).click();
  await expect(page.locator("html")).toHaveAttribute("lang", "es");
  await expect(page.getByRole("navigation", { name: "Sections" }).getByRole("button", { name: /^Cargas de trabajo/ })).toBeVisible();
});

test("persists rapid language changes in selection order", async ({ page }) => {
  const state = createInitialMockState();
  await installMockControlPlane(page, state);
  const firstStarted = Promise.withResolvers<void>();
  const releaseFirst = Promise.withResolvers<void>();
  const requestedLocales: string[] = [];
  await page.route("**/api/v1/profile/locale", async (route) => {
    const { locale } = route.request().postDataJSON() as { locale: string };
    requestedLocales.push(locale);
    if (locale === "ru") {
      firstStarted.resolve();
      await releaseFirst.promise;
    }
    await route.fallback();
  });

  await page.goto("/");
  await page.getByRole("button", { name: "Interface language" }).click();
  await page.getByRole("menuitem", { name: /Русский/ }).click();
  await firstStarted.promise;
  try {
    await page.getByRole("button", { name: "Язык интерфейса" }).click();
    const secondStarted = page.waitForRequest(
      (request) => new URL(request.url()).pathname === "/api/v1/profile/locale" && request.postDataJSON()?.locale === "zh",
      { timeout: 1000 },
    ).then(() => true, () => false);
    await page.getByRole("menuitem", { name: /中文/ }).click();
    await expect(page.locator("html")).toHaveAttribute("lang", "zh");
    expect(await secondStarted).toBe(false);
  } finally {
    releaseFirst.resolve();
  }
  await expect.poll(() => requestedLocales).toEqual(["ru", "zh"]);
  await expect.poll(() => state.users.find((user) => user.username === state.currentUsername)?.locale).toBe("zh");
});

test("supports switching language on the unauthenticated sign-in screen", async ({ page }) => {
  const state = createInitialMockState();
  state.authenticated = false;
  await installMockControlPlane(page, state);

  await page.goto("/");
  await expect(page.getByText("Sign in to Virtbyte")).toBeVisible();

  await page.getByRole("button", { name: "Interface language" }).click();
  await page.getByRole("menuitem", { name: /Русский/ }).click();
  await expect(page.getByText("Вход в Virtbyte")).toBeVisible();
  await expect(page.getByRole("button", { name: "Войти", exact: true })).toBeVisible();
});

test("translates window titles, alerts, descriptions, and buttons inside sections", async ({ page }) => {
  const state = createInitialMockState();
  state.poolStorageReady = false;
  await installMockControlPlane(page, state);

  await page.goto("/images");
  await expect(page.getByText("Image catalog")).toBeVisible();
  await expect(page.getByText("Validated images ready to clone onto new root disks")).toBeVisible();
  await expect(page.getByText("No storage available for images and ISOs")).toBeVisible();
  await expect(page.getByRole("button", { name: "Upload image" })).toBeVisible();

  await page.getByRole("button", { name: "Interface language" }).click();
  await page.getByRole("menuitem", { name: /Русский/ }).click();
  await expect(page.getByText("Каталог образов")).toBeVisible();
  await expect(page.getByText("Проверенные образы, готовые для клонирования на новые корневые диски")).toBeVisible();
  await expect(page.getByText("Нет доступного хранилища для образов и ISO")).toBeVisible();
  await expect(page.getByRole("button", { name: "Загрузить образ" })).toBeVisible();

  await page.getByRole("button", { name: "Язык интерфейса" }).click();
  await page.getByRole("menuitem", { name: /中文/ }).click();
  await expect(page.getByText("镜像目录")).toBeVisible();
  await expect(page.getByText("已校验且可克隆至新系统盘的镜像")).toBeVisible();
  await expect(page.getByText("没有可用于镜像和 ISO 的存储")).toBeVisible();
  await expect(page.getByRole("button", { name: "上传镜像" })).toBeVisible();
});

test("warns when backend runs inside a container and storage pools are unreachable", async ({ page }) => {
  const state = createInitialMockState();
  await installMockControlPlane(page, state);

  await page.route("**/api/v1/storage/image-storage", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        configured: false,
        source: "unconfigured",
        sandbox_available: true,
        running_in_container: true,
        image_dir: null,
        default_suggested_dir: "/var/lib/virtbyte/images",
        can_configure_in_ui: true,
      }),
    });
  });
  await page.route("**/api/v1/storage/pools*", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        items: [
          {
            id: "01900000-0000-7000-8000-000000000031",
            pool_uuid: "20000000-0000-4000-8000-000000000031",
            name: "host-isos",
            type: "dir",
            state: "inaccessible",
            capacity_bytes: 0,
            allocation_bytes: 0,
            available_bytes: 0,
            target_path: "/var/lib/libvirt/images/ISOs",
            node_id: "01900000-0000-7000-8000-000000000021",
            node_name: "kvm-e2e-01",
            cluster_id: "01900000-0000-7000-8000-000000000011",
            cluster_name: "Default",
            stale: false,
          },
        ],
        next_after: null,
      }),
    });
  });

  await page.goto("/storage");
  await expect(page.getByText("Storage pools may be unreachable because backend is running in a container")).toBeVisible();
  await expect(page.getByText("Backend ISO & image artifact storage")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Add pool" })).toBeVisible();
  await expect(page.getByText(/host-isos.*host machine/)).toBeVisible();

  await page.getByRole("button", { name: "Volumes" }).click();
  await expect(page.getByText("Pool may be on the host machine")).toBeVisible();

  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "Interface language" }).click();
  await page.getByRole("menuitem", { name: /Русский/ }).click();
  await expect(page.getByText("Пулы хранения могут быть недоступны, так как бэкенд запущен в контейнере")).toBeVisible();
});
