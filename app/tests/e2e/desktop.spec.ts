import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import { mockOnly, mockToken, postMock, signIn, startMock, stopMock } from "./support";

test.beforeAll(() => startMock());
test.afterAll(stopMock);

test("hotkeys can be rebound in Settings → Desktop", async ({ page }) => {
  await signIn(page);
  await page.getByRole("link", { name: "Settings" }).click();
  await page.getByRole("tab", { name: "Desktop" }).click();

  const panel = page.getByRole("tabpanel");
  const kill = panel.getByRole("button", { name: /^Kill switch / });
  await expect(kill).toHaveText("Ctrl+Alt+K");
  await kill.click();
  await expect(kill).toHaveText("Press keys…");
  await kill.press("Control+Alt+Space"); // already "Hold to talk"
  await expect(page.getByText("Already used for “Hold to talk”.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Save hotkeys" })).toBeDisabled();
  await kill.click();
  await kill.press("Control+Alt+J");
  await expect(kill).toHaveText("Ctrl+Alt+J");
  await page.getByRole("button", { name: "Save hotkeys" }).click();
  await expect(page.getByText("Hotkeys saved.")).toBeVisible();

  // The new binding works in the window; the old one doesn't.
  await page.getByRole("link", { name: "Home", exact: true }).click();
  await page.keyboard.press("Control+Alt+K");
  await expect(page.locator(".kill-result")).toHaveCount(0);
  await page.keyboard.press("Control+Alt+J");
  await expect(page.locator(".kill-result")).toContainText("Stopped 0 runs");

  // It survives a reload (stored with the desktop preferences).
  await page.reload();
  await signIn(page);
  await page.getByRole("link", { name: "Settings" }).click();
  await page.getByRole("tab", { name: "Desktop" }).click();
  await expect(panel.getByRole("button", { name: /^Kill switch / })).toHaveText("Ctrl+Alt+J");
  await page.getByRole("button", { name: "Reset to defaults" }).click();
  await page.getByRole("button", { name: "Save hotkeys" }).click();
  await expect(panel.getByRole("button", { name: /^Kill switch / })).toHaveText("Ctrl+Alt+K");
  await expect(page.getByText("Start Santro when I log in")).toBeVisible();
  await expect(page.getByText("Available in the desktop app.")).toBeVisible();
});

test("notifications: toasts by priority, and clicking opens that item", async ({
  page,
  request,
}) => {
  mockOnly(test, "notification injector (POST /mock/notify)");
  await signIn(page);
  const toast = page.locator(".notification-toast");
  await notify(request, { title: "Low key", priority: "low" });
  await page.waitForTimeout(500);
  await expect(toast).toHaveCount(0);

  await notify(request, { title: "Build finished", body: "All green.", priority: "normal" });
  await expect(toast).toContainText("Build finished");
  await toast.click();
  await expect(page).toHaveURL(/#\/notifications\?focus=ntf_/);
  const focused = page.locator(".notice-card[data-focused]");
  await expect(focused).toContainText("Build finished");
  await expect(focused).toHaveAttribute("data-read", "true");

  await notify(request, { title: "CI failed", priority: "high" });
  await expect(page.locator('.notification-toast[data-priority="high"]')).toContainText(
    "CI failed",
  );
});

async function notify(
  request: Parameters<typeof postMock>[0],
  body: { title: string; body?: string; priority: string },
) {
  const response = await request.post("http://127.0.0.1:17777/api/v1/mock/notify", {
    headers: { Authorization: `Bearer ${mockToken}` },
    data: body,
  });
  expect(response.ok()).toBe(true);
}

/** The mini window gets its token from the Tauri shell; pretend to be it. */
async function asDesktopWindow(page: Page) {
  await page.addInitScript((token) => {
    const host = window as unknown as Record<string, unknown>;
    host.isTauri = true;
    host.__TAURI_INTERNALS__ = {
      invoke: (command: string) => Promise.resolve(command === "get_token" ? token : null),
      transformCallback: () => 0,
    };
  }, mockToken);
}

test("the mini orb shows live captions", async ({ page, request }) => {
  mockOnly(test, "voice simulator (push-to-talk captions)");
  await asDesktopWindow(page);
  await page.goto("/#/mini");
  const mini = page.getByRole("main", { name: "Santro mini orb" });
  await expect(mini.getByRole("status")).toHaveText("Say “Hey Santro”");
  await postMock(request, "/voice/ptt/start");
  await expect(mini.getByRole("status")).toHaveText("Listening…");
  await expect(mini.locator(".mini-heard")).toContainText("what failed", { timeout: 10_000 });
  await postMock(request, "/voice/ptt/stop");
  await expect(mini.locator(".mini-reply")).not.toBeEmpty({ timeout: 15_000 });
  await expect(mini.getByRole("button", { name: "Open Santro" })).toBeVisible();
  await expect(page.getByRole("navigation", { name: "Main navigation" })).toHaveCount(0);
});
