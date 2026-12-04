import { expect, test } from "@playwright/test";
import type { Page } from "@playwright/test";
import { contractVersion } from "../../src/api/version";
import { getJson, mockOnly, mockToken, postMock, signIn, startMock, stopMock } from "./support";

test.beforeAll(() => startMock());
test.afterAll(stopMock);

const benchmark = {
  created_at: "2026-11-22T13:20:05Z",
  os: "windows",
  os_version: "11",
  cpu: "AMD Ryzen 7 5800H",
  cpu_cores: 8,
  ram_gb: 16,
  gpu: { name: "NVIDIA RTX 3060 Laptop", vram_gb: 12, vendor: "nvidia" },
  ollama_installed: true,
  ollama_tokens_per_s: 38.5,
  recommended_profile: "turbo",
};

/** Pretend to be the Tauri shell, which reads SANTRO_HOME/benchmark.json for the app. */
async function asDesktopApp(page: Page, file: string | null) {
  await page.addInitScript((raw) => {
    const host = window as unknown as Record<string, unknown>;
    host.isTauri = true;
    host.__TAURI_INTERNALS__ = {
      invoke: (command: string) => Promise.resolve(command === "get_benchmark" ? raw : null),
      transformCallback: () => 0,
    };
  }, file);
}

async function openSetup(page: Page) {
  await signIn(page, mockToken, { completeOnboarding: false });
  const dialog = page.getByRole("dialog", { name: "Set up Santro" });
  await expect(dialog).toBeVisible();
  return dialog;
}

async function resetUser(request: Parameters<typeof getJson>[0]) {
  const response = await request.patch("http://127.0.0.1:17777/api/v1/settings", {
    headers: { Authorization: `Bearer ${mockToken}` },
    data: {
      profile: "balanced",
      user: { name: "Santheesh", city: null, timezone: "Asia/Kolkata" },
    },
  });
  expect(response.ok()).toBe(true);
}

test.afterEach(async ({ request }) => resetUser(request));

test("walks through the PC, details, voice and summary steps", async ({ page, request }) => {
  mockOnly(test, "voice simulator and seeded profile");
  await asDesktopApp(page, JSON.stringify(benchmark));
  const setup = await openSetup(page);

  // 1. Your PC: the benchmark, the active profile, and switching to the recommended one.
  const pc = setup.getByRole("definition");
  await expect(setup.getByLabel("This PC")).toContainText("AMD Ryzen 7 5800H · 8 cores");
  await expect(setup.getByLabel("This PC")).toContainText("38.5 tokens/s");
  await expect(pc.nth(1)).toHaveText("balanced");
  await expect(setup.getByText("This PC can run the turbo profile")).toBeVisible();
  await setup.getByRole("button", { name: "Use turbo" }).click();
  await expect(setup.getByText("Santro is using the turbo profile, as recommended")).toBeVisible();
  expect((await getJson<{ profile: string }>(request, "/settings")).profile).toBe("turbo");
  await setup.getByRole("button", { name: "Next" }).click();

  // 2. About you: prefilled from settings, validated, saved.
  const name = setup.getByLabel("What should Santro call you?");
  await expect(name).toHaveValue("Santheesh");
  await name.fill("Santheesh K");
  await setup.getByLabel(/City/).fill("Chennai");
  const zone = setup.getByLabel("Time zone");
  await zone.fill("Mars/Olympus");
  await expect(setup.getByText("Not a known time zone.")).toBeVisible();
  await setup.getByRole("button", { name: "Save and continue" }).click();
  await expect(setup.getByRole("alert")).toContainText("Pick a time zone");
  await zone.fill("Asia/Kolkata");
  await expect(setup.getByText(/^It's \d\d:\d\d there now\.$/)).toBeVisible();
  await setup.getByRole("button", { name: "Save and continue" }).click();
  const user = (await getJson<{ user: Record<string, unknown> }>(request, "/settings")).user;
  expect(user).toMatchObject({ name: "Santheesh K", city: "Chennai", timezone: "Asia/Kolkata" });

  // 3. Voice: hold to talk (the mock streams mic levels), then the wake word.
  await expect(setup.getByRole("heading", { name: "Voice" })).toBeVisible();
  const talk = setup.getByRole("button", { name: "Hold to talk" });
  await talk.hover();
  await page.mouse.down();
  await expect(page.getByTestId("voice-orb")).toHaveAttribute("data-state", "listening");
  await expect
    .poll(async () => Number(await setup.getByRole("meter").getAttribute("aria-valuenow")))
    .toBeGreaterThan(0.05);
  await page.mouse.up();
  await expect(setup.getByText("Your microphone works.")).toBeVisible();
  await expect(page.getByTestId("voice-orb")).toHaveAttribute("data-state", "idle", {
    timeout: 15_000,
  });

  await setup.getByRole("button", { name: "Start" }).click();
  await expect(setup.getByRole("button", { name: /Listening \(\d+s\)/ })).toBeDisabled();
  await postMock(request, "/mock/voice-cycle"); // the mock's stand-in for "Hey Santro"
  await expect(setup.getByText("Heard “Hey Santro”.")).toBeVisible();
  await setup.getByRole("button", { name: "Next" }).click();

  // 4. Summary, then the app; setup stays closed after a reload.
  const summary = setup.getByLabel("Setup summary");
  await expect(summary).toContainText("Profile: turbo");
  await expect(summary).toContainText("Your details: saved");
  await expect(summary).toContainText("Microphone: works");
  await expect(summary).toContainText("Wake word: works");
  await setup.getByRole("button", { name: "Start using Santro" }).click();
  await expect(setup).toHaveCount(0);
  expect(await page.evaluate(() => localStorage.getItem("santro.onboarding.done"))).toBe("yes");
});

test("explains a missing benchmark and a silent microphone", async ({ page, request }) => {
  mockOnly(test, "voice simulator");
  await asDesktopApp(page, null);
  const setup = await openSetup(page);
  await expect(setup.getByText("No hardware benchmark yet.")).toBeVisible();
  await setup.getByRole("button", { name: "Next" }).click();
  await setup.getByRole("button", { name: "Save and continue" }).click();

  // A quick tap: the mic test fails unless a level was heard while listening.
  const cors = {
    "access-control-allow-origin": "*",
    "access-control-allow-headers": "authorization, content-type",
    "access-control-allow-methods": "POST, OPTIONS",
    "access-control-expose-headers": "x-santro-contract",
    "x-santro-contract": contractVersion,
  };
  await page.route("**/api/v1/voice/ptt/start", (route) =>
    route.request().method() === "OPTIONS"
      ? route.fulfill({ status: 204, headers: cors })
      : route.fulfill({
          status: 409,
          contentType: "application/json",
          headers: cors,
          body: JSON.stringify({ error: { code: "conflict", message: "No microphone found" } }),
        }),
  );
  await setup.getByRole("button", { name: "Hold to talk" }).press("Space");
  await expect(setup.getByText("No microphone found")).toBeVisible();
  await page.unroute("**/api/v1/voice/ptt/start");

  // The Core going away mid-press is reported, not left "Listening…".
  await page.route("**/api/v1/voice/ptt/start", (route) => route.abort());
  await setup.getByRole("button", { name: "Hold to talk" }).press("Space");
  await expect(setup.getByText("Couldn't reach Santro Core.")).toBeVisible();
  await page.unroute("**/api/v1/voice/ptt/start");

  await postMock(request, "/voice/stop");
  await expect(setup.getByRole("button", { name: "Turn on voice" })).toBeVisible();
  await setup.getByRole("button", { name: "Turn on voice" }).click();
  await expect(setup.getByText("Voice: idle")).toBeVisible();
  await setup.getByRole("button", { name: "Skip for now" }).click();
  await expect(setup.getByLabel("Setup summary")).toContainText("Microphone: needs a look");
  await expect(setup.getByLabel("Setup summary")).toContainText("Wake word: skipped");
});

test("shows the Core's profile in a browser and can be reopened from Settings", async ({
  page,
}) => {
  const setup = await openSetup(page);
  await expect(
    setup.getByText("The hardware benchmark is shown in the desktop app."),
  ).toBeVisible();
  await setup.getByRole("button", { name: "Skip setup" }).click();
  await expect(setup).toHaveCount(0);
  await page.getByRole("button", { name: "Run setup again" }).click();
  await expect(page.getByRole("dialog", { name: "Set up Santro" })).toBeVisible();
});
