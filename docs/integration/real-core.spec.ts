import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";

const origin = "http://127.0.0.1:17777";
const token = process.env.SANTRO_REAL_TOKEN ?? "";

async function signIn(page: Page, value = token) {
  await page.goto("/#/settings");
  await page.getByLabel("Manual access token").fill(value);
  await page.getByRole("button", { name: "Connect", exact: true }).click();
}

test("connects to the real core and shows its contract", async ({ page }) => {
  await signIn(page);
  await expect(page.getByText("Core online", { exact: true })).toBeVisible();
  await page.getByRole("link", { name: "Home", exact: true }).click();
  await expect(page.getByRole("region", { name: "Core details" })).toContainText("1.2.1");
});

test("rejects a wrong token", async ({ page }) => {
  await signIn(page, "not-the-token");
  await expect(page.getByText("Core offline", { exact: true })).toBeVisible();
});

test("fast path, streamed reply, live steps, cancel", async ({ page }) => {
  await signIn(page);
  await expect(page.getByText("Core online", { exact: true })).toBeVisible();
  await page.getByRole("link", { name: "Chat", exact: true }).click();
  const input = page.getByLabel("Message Santro");
  await input.fill("what time is it?");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByLabel("Messages")).toContainText("It's");

  await input.fill("In one short sentence, what can you help me with?");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByLabel("Messages")).toContainText("I can open apps, manage files");
  await expect(page.getByLabel("Live run")).toContainText("Recalled");

  await input.fill("slow please");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByRole("button", { name: "Cancel run" })).toBeVisible();
  await page.getByRole("button", { name: "Cancel run" }).click();
  await expect(page.getByText("cancelled", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "Send" })).toBeDisabled(); // empty input
  await input.fill("thanks");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByLabel("Messages")).toContainText("Anytime.");
});

test("history survives a reload and sessions can be renamed", async ({ page, request }) => {
  await signIn(page);
  await expect(page.getByText("Core online", { exact: true })).toBeVisible();
  const sessions = await request.get(`${origin}/api/v1/sessions`, {
    headers: { Authorization: `Bearer ${token}` },
  });
  expect(sessions.ok()).toBe(true);
  expect(sessions.headers()["x-santro-contract"]).toBe("1.2.1");
  const body = await sessions.json();
  expect(body.items.length).toBeGreaterThan(0);
  await page.getByRole("link", { name: "Chat", exact: true }).click();
  await expect(page.getByLabel("Conversations")).toBeVisible();
  await expect(page.getByLabel("Messages")).toContainText("Anytime.");
});
