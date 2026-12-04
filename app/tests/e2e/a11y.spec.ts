// Accessibility: axe-core on every page (WCAG 2.1 A/AA rules), in both themes.
// Serious and critical findings fail the test.
import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import { signIn, startMock, stopMock } from "./support";

test.beforeAll(() => startMock());
test.afterAll(stopMock);

const PAGES = ["Home", "Chat", "Activity", "Approvals", "Memory", "Notifications", "Settings"];

async function scan(page: Page, where: string) {
  const results = await new AxeBuilder({ page })
    .withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"])
    .analyze();
  const bad = results.violations.filter((v) => v.impact === "serious" || v.impact === "critical");
  const summary = bad.map(
    (v) =>
      `${where}: ${v.id} (${v.impact}) ${v.help} → ${v.nodes
        .map((n) => n.target.join(" "))
        .slice(0, 3)
        .join(" | ")}`,
  );
  expect(summary, summary.join("\n")).toEqual([]);
}

for (const theme of ["dark", "light"] as const) {
  test(`every page passes axe (${theme} theme)`, async ({ page }) => {
    test.setTimeout(90_000);
    await page.addInitScript((value) => localStorage.setItem("santro.theme", value), theme);
    await signIn(page);
    for (const name of PAGES) {
      await page.getByRole("link", { name, exact: true }).click();
      await expect(page.getByRole("heading", { level: 1 }).first()).toBeVisible();
      await page.waitForTimeout(300);
      await scan(page, `${name} (${theme})`);
    }
    await page.getByRole("tab", { name: "Desktop" }).click();
    await scan(page, `Settings → Desktop (${theme})`);
  });
}

test("the onboarding dialog passes axe", async ({ page }) => {
  await signIn(page, undefined, { completeOnboarding: false });
  await expect(page.getByRole("dialog", { name: "Set up Santro" })).toBeVisible();
  await scan(page, "Onboarding");
});

test("keyboard only: skip link, command palette, chat, and an approval", async ({ page }) => {
  await signIn(page);
  await page.goto("/#/");
  await expect(page.getByText("Core online", { exact: true })).toBeVisible();

  // Tab reaches "Skip to content" (the first stop on the page; Tab wraps around, and where
  // focus starts depends on what was focused before), which moves focus into the page.
  const skip = page.getByRole("link", { name: "Skip to content" });
  for (let i = 0; i < 60 && !(await skip.evaluate((el) => el === document.activeElement)); i += 1)
    await page.keyboard.press("Tab");
  await expect(skip).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.locator("#main-content")).toBeFocused();

  // Ctrl/Cmd+K opens the palette; Tab to a page and Enter goes there.
  await page.keyboard.press("ControlOrMeta+k");
  const palette = page.getByRole("dialog", { name: "Jump to" });
  await expect(palette).toBeVisible();
  const chat = palette.getByRole("button", { name: "Chat" });
  for (let i = 0; i < 12 && !(await chat.evaluate((el) => el === document.activeElement)); i += 1)
    await page.keyboard.press("Tab");
  await expect(chat).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(palette).toHaveCount(0);
  await expect(page).toHaveURL(/#\/chat/);

  // Type and send with Enter; the approval dialog takes focus and is answered by keyboard.
  const input = page.getByLabel("Message Santro");
  for (let i = 0; i < 40 && !(await input.evaluate((el) => el === document.activeElement)); i += 1)
    await page.keyboard.press("Tab");
  await expect(input).toBeFocused();
  await page.keyboard.type("please approve this issue");
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("alertdialog");
  await expect(dialog).toBeVisible();
  await expect(dialog.locator(":focus")).toHaveCount(1); // focus moved into the dialog
  for (let i = 0; i < 10; i += 1) {
    if (
      await dialog
        .getByRole("button", { name: "Approve", exact: true })
        .evaluate((el) => el === document.activeElement)
    )
      break;
    await page.keyboard.press("Tab");
  }
  await expect(dialog.getByRole("button", { name: "Approve", exact: true })).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(dialog).toHaveCount(0);
  await expect(page.getByLabel("Messages")).toContainText(/I filed issue #42|Saved approved.txt/);
});
