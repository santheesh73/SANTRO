import { expect, test } from "@playwright/test";
import { mockOnly, sendChat, signIn, startMock, stopMock } from "./support";

// A mock whose approvals expire after 4 seconds.
test.beforeAll(() => startMock(["--approval-ttl", "4"]));
test.afterAll(stopMock);

test("an approval counts down, expires, and can't be approved afterwards", async ({ page }) => {
  mockOnly(test, "short approval TTL (--approval-ttl)");
  await signIn(page);
  await page.getByRole("link", { name: "Chat", exact: true }).click();
  await sendChat(page, "approve this issue");
  const dialog = page.getByRole("alertdialog");
  await expect(dialog.locator(".approval-timer")).toHaveText(/[1-4]s/);
  // Either the card shows "Expired" with disabled buttons, or the core's approval.resolved
  // (expired) has already closed it: both mean nothing can be approved any more.
  await expect(dialog).toHaveCount(0, { timeout: 15_000 });
  await expect(page.getByLabel("Messages")).toContainText("The approval expired");
  await page.getByRole("link", { name: /Approvals/ }).click();
  const recent = page.getByRole("region", { name: "Recent decisions" });
  await expect(recent.getByRole("listitem").first()).toContainText("Expired");
});
