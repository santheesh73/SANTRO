import { expect, test } from "@playwright/test";
import type { APIRequestContext, Page } from "@playwright/test";
import type { components } from "../../src/api/schema";
import { api, authHeaders, getJson, mockOnly, signIn, startMock, stopMock } from "./support";

type VoiceMode = components["schemas"]["VoiceModeInfo"];
type Settings = components["schemas"]["Settings"];
type Health = components["schemas"]["Health"];

test.beforeAll(() => startMock());
test.afterAll(stopMock);

async function switchTo(request: APIRequestContext, mode: string) {
  const response = await request.put(`${api}/modes/active`, {
    headers: authHeaders(),
    data: { mode },
  });
  expect(response.ok()).toBe(true);
}

const chip = (page: Page, name: string) =>
  page.getByRole("radiogroup", { name: "Voice mode" }).getByRole("radio", { name });

test.beforeEach(async ({ page, request }) => {
  await switchTo(request, "normal");
  await signIn(page);
});

test("switch from Home, the palette and another client", async ({ page, request }) => {
  await page.goto("/#/");
  await expect(chip(page, "Normal")).toHaveAttribute("aria-checked", "true");
  await chip(page, "Monster").click();
  await expect(chip(page, "Monster")).toHaveAttribute("aria-checked", "true");
  await expect(page.locator("html")).toHaveAttribute("data-mode", "monster");
  expect((await getJson<Health>(request, "/health")).active_mode).toBe("monster");

  await page.keyboard.press("ControlOrMeta+k");
  await page.getByRole("button", { name: "Switch to Work mode" }).click();
  await expect(chip(page, "Work")).toHaveAttribute("aria-checked", "true");

  await switchTo(request, "light"); // e.g. said by voice: the app follows mode.changed
  await expect(chip(page, "Light")).toHaveAttribute("aria-checked", "true");
  await expect(page.locator("html")).toHaveAttribute("data-mode", "light");
});

test("mode hotkeys", async ({ page, request }) => {
  await page.goto("/#/");
  await expect(chip(page, "Normal")).toHaveAttribute("aria-checked", "true");
  await page.keyboard.press("Control+Alt+3");
  await expect(chip(page, "Light")).toHaveAttribute("aria-checked", "true");
  await page.keyboard.press("Control+Alt+M");
  await expect(chip(page, "Work")).toHaveAttribute("aria-checked", "true");
  expect((await getJson<Health>(request, "/health")).active_mode).toBe("work");
});

test("preview speaks without switching", async ({ page, request }) => {
  mockOnly(test, "running voice process");
  await page.goto("/#/");
  await page.getByRole("button", { name: "Preview Monster mode" }).click();
  await expect(page.getByTestId("voice-orb")).toHaveAttribute("data-state", "speaking");
  expect((await getJson<Health>(request, "/health")).active_mode).toBe("normal");
});

test("edit a mode's voice, then reset it", async ({ page, request }) => {
  await page.goto("/#/settings");
  await page.getByRole("tab", { name: "Voice modes", exact: true }).click();
  await page
    .getByRole("tablist", { name: "Mode to edit" })
    .getByRole("tab", { name: /Work/ })
    .click();
  const editor = page.getByRole("region", { name: "Work mode" });
  await editor.getByRole("slider", { name: "Speed" }).focus();
  await page.keyboard.press("End");
  await editor.getByRole("slider", { name: "Pitch" }).focus();
  await page.keyboard.press("Home");
  await editor.getByRole("button", { name: "Save Work" }).click();
  await expect(editor.getByRole("status")).toHaveText("Work saved.");
  let work = (await getJson<VoiceMode[]>(request, "/modes")).find((m) => m.id === "work");
  expect(work?.tts.speed).toBe(1.4);
  expect(work?.fx.pitch_semitones).toBe(-6);
  expect(work?.overridden).toBe(true);

  await page
    .getByRole("region", { name: "Work mode" })
    .getByRole("button", { name: "Reset to preset" })
    .click();
  await expect
    .poll(async () => {
      work = (await getJson<VoiceMode[]>(request, "/modes")).find((m) => m.id === "work");
      return work?.overridden;
    })
    .toBe(false);
  expect(work?.tts.speed).toBe(1.08);
});

test("auto-switch rules and switching options", async ({ page, request }) => {
  await page.goto("/#/settings");
  await page.getByRole("tab", { name: "Voice modes", exact: true }).click();
  const rules = page.getByRole("group", { name: "Auto-switch" });
  await rules.getByRole("checkbox", { name: "Auto-switch on" }).check();
  await rules.getByRole("button", { name: "Add rule" }).click();
  await rules.getByRole("group", { name: "Rule 1" }).getByLabel("Until").fill("17:30");
  await rules.getByRole("button", { name: "Save auto-switch" }).click();
  await expect
    .poll(async () => (await getJson<Settings>(request, "/settings")).modes?.auto_switch)
    .toEqual({
      enabled: true,
      rules: [
        { mode: "work", days: ["mon", "tue", "wed", "thu", "fri"], start: "09:00", end: "17:30" },
      ],
    });

  await rules.getByRole("button", { name: "Remove rule 1" }).click();
  await rules.getByRole("checkbox", { name: "Auto-switch on" }).uncheck();
  await rules.getByRole("button", { name: "Save auto-switch" }).click();
  await page.getByRole("checkbox", { name: "Play a short sound first" }).uncheck();
  await expect
    .poll(async () => (await getJson<Settings>(request, "/settings")).modes)
    .toMatchObject({ earcons: false, auto_switch: { enabled: false, rules: [] } });
  await page.getByRole("checkbox", { name: "Play a short sound first" }).check();
});
