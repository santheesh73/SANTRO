import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import { getJson, mockOnly, onReal, sendChat, signIn, startMock, stopMock } from "./support";

type Action = { tool: string; status: string; session_id: string | null };

test.beforeAll(() => startMock());
test.afterAll(stopMock);

test.beforeEach(async ({ page }) => {
  await signIn(page);
  await page.getByRole("link", { name: "Chat", exact: true }).click();
});

const modal = (page: Page) => page.getByRole("alertdialog");

test("a write approval pops up on any page; approving runs it", async ({ page, request }) => {
  // Mock: files a GitHub issue. Real core (scripted model): writes a file with fs.write.
  const tool = onReal ? "fs.write" : "github.create_issue";
  await sendChat(page, "please approve this issue");
  const dialog = modal(page);
  await expect(dialog).toContainText(tool);
  if (!onReal) await expect(dialog).toContainText("You asked me to file a GitHub issue.");
  await expect(dialog.locator(".tier-badge")).toHaveText("write");
  await expect(dialog).not.toContainText("approve it here in the app");

  await dialog.getByRole("button", { name: "Approve", exact: true }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByLabel("Messages")).toContainText(
    onReal ? "Saved approved.txt." : "I filed issue #42",
  );
  await expect(page.getByRole("link", { name: /Approvals/ })).not.toContainText("1");
  await expect
    .poll(async () => {
      const { items } = await getJson<{ items: Action[] }>(request, "/actions");
      return items.find((action) => action.tool === tool);
    })
    .toMatchObject({ tool, status: "succeeded" });
});

test("an email approval shows the email; denying stops it", async ({ page }) => {
  mockOnly(test, "email approval script");
  await sendChat(page, "approve this email to my landlord");
  const dialog = modal(page);
  const email = dialog.getByLabel("Email preview");
  await expect(email).toContainText("landlord@example.com");
  await expect(email).toContainText("Rent for December");
  await expect(email).toContainText("I'll pay the rent on Friday");
  await dialog.getByRole("button", { name: "Deny" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByLabel("Messages")).toContainText("Okay, I won't do that.");

  await page.getByRole("link", { name: /Approvals/ }).click();
  const recent = page.getByRole("region", { name: "Recent decisions" });
  await expect(recent.getByRole("listitem").first()).toContainText("google.send_email");
  await expect(recent.getByRole("listitem").first()).toContainText("Denied");
});

test("a dangerous approval is app-only and shows the exact command", async ({ page }) => {
  await sendChat(page, "approve running this shell command");
  const dialog = modal(page);
  await expect(dialog.locator(".tier-badge")).toHaveText("dangerous");
  await expect(dialog).toContainText("Dangerous action: approve it here in the app.");
  const command = dialog.getByLabel("Command preview");
  await expect(command).toContainText(onReal ? "$ git --version" : "$ git status");
  if (!onReal) await expect(command).toContainText("in ~/Documents/santro");
  await dialog.getByText("Exact arguments").click();
  await expect(dialog).toContainText('"argv"');
  await dialog.getByRole("button", { name: "Approve", exact: true }).click();
  await expect(page.getByLabel("Messages")).toContainText(
    onReal ? "Ran git --version." : "clean working tree",
  );
});

test("outside content gets a warning banner and is app-only", async ({ page }) => {
  mockOnly(test, "untrusted-origin approval script");
  await sendChat(page, "approve this email, untrusted");
  const dialog = modal(page);
  await expect(dialog.getByRole("note")).toContainText(
    "This action was triggered by content from an email or web page",
  );
  await expect(dialog).toContainText("Based on outside content: approve it here in the app.");
  await dialog.getByRole("button", { name: "Deny" }).click();
  await expect(dialog).toHaveCount(0);
});

test("several approvals queue; 'review later' moves on; the page lists them", async ({ page }) => {
  mockOnly(test, "approval scripts");
  await sendChat(page, "approve this issue");
  await expect(modal(page)).toContainText("github.create_issue");
  await modal(page).getByRole("button", { name: "Review later" }).click();
  await expect(modal(page)).toHaveCount(0);
  // One run at a time per conversation: the second request goes in a new one.
  await page.getByRole("button", { name: "New conversation" }).click();
  await sendChat(page, "approve this email");
  await expect(modal(page)).toContainText("google.send_email");
  await expect(modal(page)).toContainText("1 of 2 waiting");
  await modal(page).getByRole("button", { name: "Review later" }).click();
  await expect(page.getByRole("link", { name: /Approvals/ })).toContainText("2");

  await page.getByRole("link", { name: /Approvals/ }).click();
  await expect(modal(page)).toHaveCount(0); // never on top of the Approvals page itself
  const waiting = page.getByRole("region", { name: /Waiting/ });
  await expect(waiting.getByRole("article")).toHaveCount(2);
  await waiting
    .getByRole("article", { name: /github.create_issue/ })
    .getByRole("button", { name: "Approve", exact: true })
    .click();
  await waiting
    .getByRole("article", { name: /google.send_email/ })
    .getByRole("button", { name: "Deny" })
    .click();
  await expect(page.getByText("Nothing waiting for you.")).toBeVisible();
});

test("activity lists actions live, filters them and opens details", async ({ page }) => {
  mockOnly(test, "seeded actions and approval script");
  await sendChat(page, "approve this issue");
  await modal(page).getByRole("button", { name: "Approve", exact: true }).click();
  await expect(page.getByLabel("Messages")).toContainText("I filed issue #42");

  await page.getByRole("link", { name: "Activity", exact: true }).click();
  const table = page.getByRole("table");
  await expect(table.getByRole("row").nth(1)).toContainText("github.create_issue");
  await page.getByLabel("Filter by status").selectOption("succeeded");
  await expect(table.getByRole("row").nth(1)).toContainText("succeeded");
  await page.getByLabel("Filter by status").selectOption("denied");
  await expect(table.locator("tbody tr").first()).toContainText("denied");

  await page.getByLabel("Filter by status").selectOption("");
  await page.getByLabel("Filter by tool").selectOption("github.create_issue");
  await table.getByRole("button", { name: "github.create_issue" }).first().click();
  const drawer = page.getByRole("dialog");
  await expect(drawer).toContainText("Created issue #42");
  await expect(drawer).toContainText('"repo"');
  await drawer.getByRole("button", { name: "Open conversation" }).click();
  await expect(page).toHaveURL(/#\/chat/);
  await expect(page.getByLabel("Messages")).toContainText("approve this issue");
});

test("the kill switch stops a running run, from the button and the hotkey", async ({ page }) => {
  await sendChat(page, "slow please");
  await expect(page.getByRole("button", { name: "Cancel run" })).toBeVisible();
  await page.getByRole("button", { name: "Kill switch" }).click();
  const result = page.locator(".kill-result");
  await expect(result).toContainText("Stopped 1 runs");
  await expect(page.getByText("cancelled", { exact: true })).toBeVisible();
  await result.getByRole("button", { name: "Dismiss" }).click();

  await sendChat(page, "slow again please");
  await expect(page.getByRole("button", { name: "Cancel run" })).toBeVisible();
  await page.locator("body").press("Control+Alt+k");
  await expect(result).toContainText("Stopped 1 runs");
});
