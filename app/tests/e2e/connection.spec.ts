import { setTimeout as delay } from "node:timers/promises";
import { expect, test } from "@playwright/test";
import { contractVersion } from "../../src/api/version";
import {
  healthUrl,
  mockOnly,
  onReal,
  postMock,
  sendChat,
  signIn,
  startMock,
  stopMock,
} from "./support";

test.beforeAll(() => startMock());
test.afterAll(stopMock);

test("reads the handshake and displays all six voice states", async ({ page, request }) => {
  mockOnly(test, "voice simulator (POST /mock/voice-cycle)");
  await signIn(page);
  await expect(page.getByText("Core online", { exact: true })).toBeVisible();
  await page.getByRole("link", { name: "Home", exact: true }).click();
  await expect(page.getByRole("region", { name: "Core details" })).toContainText(contractVersion);
  await expect(page.getByText("Ready to listen")).toBeVisible();
  const orb = page.getByTestId("voice-orb");
  await postMock(request, "/mock/voice-cycle");
  for (const state of ["listening", "thinking", "speaking", "idle"]) {
    await expect(orb).toHaveAttribute("data-state", state);
  }
  await postMock(request, "/voice/mute");
  await expect(orb).toHaveAttribute("data-state", "muted");
  await postMock(request, "/voice/stop");
  await expect(orb).toHaveAttribute("data-state", "disabled");
  await postMock(request, "/voice/start");
});

test("recovers automatically after the mock process stops and restarts", async ({ page }) => {
  mockOnly(test, "quick restart (the real core takes longer than the test allows)");
  await signIn(page);
  await expect(page.getByText("Core online", { exact: true })).toBeVisible();
  await page.getByRole("link", { name: "Home", exact: true }).click();
  try {
    await stopMock();
    await expect(page.getByText("Core offline", { exact: true }).first()).toBeVisible();
    await expect(page.getByText("uv run python -m santro")).toBeVisible();
  } finally {
    await startMock();
  }
  await expect(page.getByText("Core online", { exact: true })).toBeVisible({ timeout: 12_000 });
  await expect(page.getByText("Ready to listen")).toBeVisible();
});

test("blocks navigation when REST reports an incompatible major version", async ({ page }) => {
  await page.route(healthUrl, async (route) => {
    const response = await route.fetch();
    await route.fulfill({
      response,
      headers: { ...response.headers(), "x-santro-contract": "2.0.0" },
    });
  });
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Core/App version mismatch" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Settings" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Open navigation" })).toBeDisabled();
});

test("recovers from an invalid token and persists the chosen theme", async ({ page }) => {
  await signIn(page, "invalid-token");
  await expect(page.getByText("Core offline", { exact: true })).toBeVisible();
  await signIn(page);
  await expect(page.getByText("Core online", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Use light theme" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
  await page.keyboard.press("ControlOrMeta+k");
  await expect(page.getByRole("dialog", { name: "Jump to" })).toBeVisible();
  await page.getByRole("dialog").getByRole("button", { name: "Home" }).click();
  await expect(page.getByRole("heading", { name: "Home" })).toBeVisible();
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
});

test("streams replies and run steps, and cancels a slow run", async ({ page }) => {
  await signIn(page);
  await expect(page.getByText("Core online", { exact: true })).toBeVisible();
  await page.getByRole("link", { name: "Chat", exact: true }).click();
  await page.getByLabel("Message Santro").fill("hello from chat");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText("Here's what I found about", { exact: false })).toBeVisible();
  await expect(page.getByLabel("Live run")).toContainText("Recall");
  await page.getByLabel("Message Santro").fill("slow please");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByRole("button", { name: "Cancel run" })).toBeVisible();
  if (!onReal) await expect(page.getByLabel("Live run")).toContainText("step 1/10");
  await page.getByRole("button", { name: "Cancel run" }).click();
  await expect(page.getByText("cancelled", { exact: true })).toBeVisible();
  await page.getByLabel("Message Santro").fill("continue after cancellation");
  await expect(page.getByRole("button", { name: "Send" })).toBeEnabled();
  if (onReal) return; // the scripted real model can't be told to fail a run
  await page.getByLabel("Message Santro").fill("fail this run");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByLabel("Live run")).toContainText("failed");
});

test("chat works again when the core restarts in the middle of a reply", async ({ page }) => {
  mockOnly(test, "quick restart and slow script");
  await signIn(page);
  await page.getByRole("link", { name: "Chat", exact: true }).click();
  await sendChat(page, "slow please");
  await expect(page.getByRole("button", { name: "Cancel run" })).toBeVisible();
  try {
    await stopMock();
    await expect(page.getByText("Core offline", { exact: true }).first()).toBeVisible();
  } finally {
    await startMock();
  }
  await expect(page.getByText("Core online", { exact: true })).toBeVisible({ timeout: 12_000 });
  await expect(page.getByRole("button", { name: "Cancel run" })).toHaveCount(0);
  await expect(page.locator(".message").first()).toBeVisible(); // a conversation is loaded again
  await sendChat(page, "are you back?");
  await expect(page.getByLabel("Messages")).toContainText("are you back?");
  await expect(page.locator(".message-assistant").last()).toContainText(/\w/, { timeout: 10_000 });
});

test("a message sent while the conversation loads stays on screen", async ({ page }) => {
  mockOnly(test, "seeded conversations");
  await signIn(page);
  // The history was read before the message was stored, and arrives after it.
  await page.route(/\/sessions\/[^/]+\/messages\?/, async (route) => {
    const response = await route.fetch();
    await delay(1500);
    await route.fulfill({ response });
  });
  const loaded = page.waitForResponse(/\/sessions\/[^/]+\/messages\?/);
  await page.getByRole("link", { name: "Chat", exact: true }).click();
  await expect(page.locator('.session-item[data-selected="true"]')).toBeVisible();
  await sendChat(page, "hello from the gap");
  const mine = page.locator(".message-user").filter({ hasText: "hello from the gap" });
  await expect(mine).toBeVisible();
  await (await loaded).finished();
  await expect(page.locator(".message-user")).not.toHaveCount(1); // the history is there too
  await expect(mine).toBeVisible();
});
