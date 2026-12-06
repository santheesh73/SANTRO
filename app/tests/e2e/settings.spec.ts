import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import type { components } from "../../src/api/schema";
import { getJson, mockOnly, signIn, startMock, stopMock } from "./support";

type Settings = components["schemas"]["Settings"];
type Tool = components["schemas"]["Tool"];
type VoiceOption = components["schemas"]["VoiceOption"];

test.beforeAll(() => startMock());
test.afterAll(stopMock);

async function openSection(page: Page, name: string) {
  await page.getByRole("tab", { name, exact: true }).click();
  await expect(page.getByRole("tabpanel", { name })).toBeVisible();
}

async function save(page: Page, label: string) {
  await page.getByRole("tabpanel").getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByRole("tabpanel").getByRole("status")).toHaveText(`${label} saved.`);
}

async function addItem(page: Page, list: string, item: string) {
  await page.getByRole("textbox", { name: `Add to ${list}` }).fill(item);
  await page.getByRole("button", { name: `Add to ${list}` }).click();
}

/** Reload the app and reopen the section: the values must come back from the core. */
async function reopen(page: Page, name: string) {
  await page.reload();
  await signIn(page); // a manual token lives only in memory, by design
  await page.goto("/#/settings");
  await openSection(page, name);
}

test.beforeEach(async ({ page }) => {
  await signIn(page);
  await page.goto("/#/settings");
});

test("you, profile and models round-trip", async ({ page, request }) => {
  await openSection(page, "You");
  await page.getByLabel("City", { exact: true }).fill("Coimbatore");
  await page.getByLabel("Latitude", { exact: true }).fill("11.0168");
  await page.getByLabel("Longitude", { exact: true }).fill("76.9558");
  await page
    .getByLabel("Time zone (IANA, e.g. Asia/Kolkata)", { exact: true })
    .fill("Asia/Kolkata");
  await save(page, "You");

  // Pick a profile other than the current one, so there is something to save.
  const current = (await getJson<Settings>(request, "/settings")).profile;
  const profile = current === "lite" ? "balanced" : "lite";
  await openSection(page, "Profile");
  await page.getByRole("combobox", { name: "Profile", exact: true }).selectOption(profile);
  await save(page, "Profile");

  await openSection(page, "Models");
  await page.getByLabel("Main model", { exact: true }).fill("qwen3:4b");
  await save(page, "Models");

  const stored = await getJson<Settings>(request, "/settings");
  expect(stored.user).toMatchObject({
    city: "Coimbatore",
    latitude: 11.0168,
    longitude: 76.9558,
    timezone: "Asia/Kolkata",
  });
  expect(stored.profile).toBe(profile);
  expect(stored.models.main).toBe("qwen3:4b");

  await reopen(page, "You");
  await expect(page.getByLabel("City", { exact: true })).toHaveValue("Coimbatore");
  await expect(page.getByLabel("Latitude", { exact: true })).toHaveValue("11.0168");
});

test("the reply voice is picked from /voice/voices, male or female", async ({ page, request }) => {
  const voices = await getJson<VoiceOption[]>(request, "/voice/voices");
  const female = voices.find((voice) => voice.gender === "female" && !voice.current);
  const male = voices.find((voice) => voice.gender === "male");
  if (!female || !male) throw new Error("the catalog must offer both genders");
  await openSection(page, "Models");
  const picker = page.getByRole("combobox", { name: "Voice", exact: true });
  await expect(picker.locator("option", { hasText: `${male.name} — male` })).toHaveCount(1);
  await picker.selectOption(female.id);
  await save(page, "Models");
  expect((await getJson<Settings>(request, "/settings")).models.tts_voice).toBe(female.id);
  const after = await getJson<VoiceOption[]>(request, "/voice/voices");
  expect(after.find((voice) => voice.current)?.id).toBe(female.id);

  await reopen(page, "Models");
  await expect(picker).toHaveValue(female.id);
  const label = `${female.name} — female${female.accent ? `, ${female.accent}` : ""}`;
  await expect(picker.locator("option:checked")).toHaveText(
    female.installed ? label : `${label} (not downloaded)`,
  );
});

test("voice, with devices from /voice/devices and validation", async ({ page, request }) => {
  mockOnly(test, "audio devices (the real core needs the voice extra)");
  await openSection(page, "Voice");
  const sensitivity = page.getByLabel("Sensitivity", { exact: true });
  await sensitivity.fill("2");
  await expect(page.getByText("At most 1")).toBeVisible();
  await expect(page.getByRole("button", { name: "Save", exact: true })).toBeEnabled();
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByRole("tabpanel").getByRole("status")).toHaveCount(0); // blocked client-side

  await sensitivity.fill("0.7");
  await page.getByLabel("Push-to-talk only (no wake word)", { exact: true }).check();
  await page.getByLabel("Microphone", { exact: true }).selectOption("USB Headset, Core Audio");
  await save(page, "Voice");
  const voice = (await getJson<Settings>(request, "/settings")).voice;
  expect(voice).toMatchObject({
    sensitivity: 0.7,
    ptt_only: true,
    input_device: "USB Headset, Core Audio",
    output_device: null,
  });
});

test("cloud shows the data notice and saves its choices", async ({ page, request }) => {
  await openSection(page, "Cloud");
  await expect(page.getByRole("note")).toContainText("off by default");
  await expect(page.getByRole("note")).toContainText("Google Gemini");
  await page.getByLabel("Use cloud", { exact: true }).check();
  await page.getByLabel("Provider", { exact: true }).selectOption("gemini");
  await page.getByLabel("Model", { exact: true }).fill("gemini-2.5-flash");
  await page.getByRole("checkbox", { name: "long context" }).check();
  await save(page, "Cloud");
  expect((await getJson<Settings>(request, "/settings")).cloud).toMatchObject({
    enabled: true,
    provider: "gemini",
    model: "gemini-2.5-flash",
  });
  expect((await getJson<Settings>(request, "/settings")).cloud?.use_for).toContain("long_context");
});

test("quiet hours, briefs (reordering) and telegram round-trip", async ({ page, request }) => {
  await openSection(page, "Quiet hours");
  await page.getByLabel("Start", { exact: true }).fill("22:30");
  await save(page, "Quiet hours");

  await openSection(page, "Briefs");
  await page.getByLabel("Morning brief at", { exact: true }).fill("07:15");
  const before = (await getJson<Settings>(request, "/settings")).briefs?.sections ?? [];
  const first = before[0] ?? "";
  await page.getByRole("button", { name: `Move ${first} down` }).click();
  await addItem(page, "Sections, in order", "focus");
  await save(page, "Briefs");

  await openSection(page, "Telegram");
  await page.getByLabel("Enabled", { exact: true }).check();
  await page.getByLabel("Allowed chat ID", { exact: true }).fill("123456789");
  await save(page, "Telegram");

  const stored = await getJson<Settings>(request, "/settings");
  expect(stored.quiet_hours?.start).toBe("22:30");
  expect(stored.briefs?.morning_time).toBe("07:15");
  expect(stored.briefs?.sections).toEqual([before[1], first, ...before.slice(2), "focus"]);
  expect(stored.telegram).toEqual({ enabled: true, allowed_chat_id: 123456789 });

  await reopen(page, "Briefs");
  await expect(page.getByRole("group", { name: "Sections, in order" })).toContainText("focus");
});

test("watchers, memory folders, file access and shell round-trip", async ({ page, request }) => {
  await openSection(page, "Watchers");
  const github = page.getByRole("group", { name: "GitHub CI" });
  await github.getByLabel("Enabled", { exact: true }).check();
  await github.getByLabel("Check every (seconds)", { exact: true }).fill("600");
  await addItem(page, "Repositories (owner/name)", "santheesh73/SANTRO");
  const jobs = page.getByRole("group", { name: "Job feeds" });
  await jobs.getByLabel("Enabled", { exact: true }).check();
  await addItem(page, "Keywords", "GenAI");
  await save(page, "Watchers");

  await openSection(page, "Memory folders");
  await addItem(page, "Folders", "~/Documents/notes");
  await save(page, "Memory folders");

  await openSection(page, "File access");
  const roots = (await getJson<Settings>(request, "/settings")).fs?.allowed_roots ?? [];
  const dropped = roots.at(-1) ?? "";
  await page.getByRole("button", { name: `Remove ${dropped}` }).click();
  await addItem(page, "Allowed folders", "~/code");
  await save(page, "File access");

  await openSection(page, "Shell");
  await addItem(page, "Allowed programs", "cargo");
  await save(page, "Shell");

  const stored = await getJson<Settings>(request, "/settings");
  expect(stored.watchers?.github_ci).toMatchObject({
    enabled: true,
    interval_s: 600,
    repos: ["santheesh73/SANTRO"],
  });
  expect(stored.watchers?.jobs?.enabled).toBe(true);
  expect(stored.watchers?.jobs?.keywords).toContain("GenAI");
  expect(stored.ingest?.folders).toEqual(["~/Documents/notes"]);
  expect(stored.fs?.allowed_roots).toEqual([...roots.slice(0, -1), "~/code"]);
  expect(stored.shell?.allowlist).toContain("cargo");

  await reopen(page, "Shell");
  await expect(page.getByRole("group", { name: "Allowed programs" })).toContainText("cargo");
});

test("server-side validation errors land on the field", async ({ page }) => {
  await openSection(page, "You");
  await page
    .getByLabel("Time zone (IANA, e.g. Asia/Kolkata)", { exact: true })
    .fill("Mars/Olympus_Mons");
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByRole("alert").first()).toBeVisible();
  await expect(
    page.getByLabel("Time zone (IANA, e.g. Asia/Kolkata)", { exact: true }),
  ).toHaveAttribute("aria-invalid", "true");
  await page.getByRole("button", { name: "Discard changes" }).click();
  await expect(
    page.getByLabel("Time zone (IANA, e.g. Asia/Kolkata)", { exact: true }),
  ).not.toHaveValue("Mars/Olympus_Mons");
});

test("tools can be switched off and on, with tier badges", async ({ page, request }) => {
  await openSection(page, "Tools");
  const tools = await getJson<Tool[]>(request, "/tools");
  const target = tools.find((tool) => tool.enabled) ?? tools[0];
  if (!target) throw new Error("the mock lists no tools");
  const toggle = page.getByLabel(`Enable ${target.name}`, { exact: true });
  await expect(page.getByRole("region", { name: `${target.server} tools` })).toContainText(
    target.tier,
  );
  await toggle.uncheck();
  await expect
    .poll(async () =>
      (await getJson<Tool[]>(request, "/tools")).find((t) => t.name === target.name),
    )
    .toMatchObject({ enabled: false });
  await toggle.check();
  await expect
    .poll(async () =>
      (await getJson<Tool[]>(request, "/tools")).find((t) => t.name === target.name),
    )
    .toMatchObject({ enabled: true });
});
