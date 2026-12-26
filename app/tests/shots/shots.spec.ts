// Captures every screen and state against the mock, in both themes, as WebP files in SHOTS_DIR.
// States the mock can't hold still (a voice state, an expired approval, a diff preview) are sent
// to the page as contract events on its own WebSocket.
import { mkdir, writeFile } from "node:fs/promises";
import { join, resolve } from "node:path";
import { expect, test } from "@playwright/test";
import type { APIRequestContext, Page, WebSocketRoute } from "@playwright/test";
import type { components } from "../../src/api/schema";
import {
  api,
  authHeaders,
  mockToken,
  postMock,
  sendChat,
  signIn,
  startMock,
  stopMock,
} from "../e2e/support";

type Approval = components["schemas"]["Approval"];
type VoiceState = components["schemas"]["VoiceStatus"]["state"];

const out = resolve(process.env.SHOTS_DIR ?? "test-results/shots");
const QUALITY = 0.7;
const MAX_HEIGHT = 2400; // very long pages are cut: the pattern shows, the file stays small

test.beforeAll(() => startMock(["--approval-ttl", "600"]));
test.afterAll(stopMock);

const benchmark = JSON.stringify({
  created_at: "2026-11-22T13:20:05Z",
  os: "windows",
  os_version: "11",
  cpu: "AMD Ryzen 7 5800H",
  cpu_cores: 8,
  ram_gb: 16,
  gpu: { name: "NVIDIA RTX 3060 Laptop", vram_gb: 6, vendor: "nvidia" },
  ollama_installed: true,
  ollama_tokens_per_s: 38.5,
  recommended_profile: "turbo",
});

/** The Tauri shell, for screens that read the token or the benchmark through it. */
async function asDesktopApp(page: Page) {
  await page.addInitScript(
    ([token, raw]) => {
      const host = window as unknown as Record<string, unknown>;
      host.isTauri = true;
      host.__TAURI_INTERNALS__ = {
        invoke: (command: string) =>
          Promise.resolve(
            command === "get_token" ? token : command === "get_benchmark" ? raw : null,
          ),
        transformCallback: () => 0,
      };
    },
    [mockToken, benchmark] as const,
  );
}

/** Contract events straight to the page, next to the mock's own. */
async function eventChannel(page: Page) {
  let socket: WebSocketRoute | undefined;
  await page.routeWebSocket(/\/api\/v1\/events/, (route) => {
    route.connectToServer();
    socket = route;
  });
  let sequence = 0;
  return (type: string, data: unknown, session: string | null = null) => {
    sequence += 1;
    socket?.send(
      JSON.stringify({
        v: 1,
        id: `evt_shot${sequence}`,
        ts: new Date().toISOString(),
        session_id: session,
        type,
        data,
      }),
    );
  };
}

/** Playwright writes PNG or JPEG. WebP is a tenth of the size, and the repository keeps these. */
async function toWebp(page: Page, png: Buffer): Promise<string> {
  const encoder = await page.context().newPage();
  try {
    return await encoder.evaluate(
      async ([source, quality]) => {
        const image = new Image();
        image.src = `data:image/png;base64,${source}`;
        await image.decode();
        const canvas = document.createElement("canvas");
        canvas.width = image.naturalWidth;
        canvas.height = image.naturalHeight;
        canvas.getContext("2d")?.drawImage(image, 0, 0);
        return canvas.toDataURL("image/webp", quality).split(",")[1] ?? "";
      },
      [png.toString("base64"), QUALITY] as const,
    );
  } finally {
    await encoder.close();
  }
}

function shooter(page: Page, theme: string) {
  return async (name: string, options: { full?: boolean } = {}) => {
    const size = page.viewportSize() ?? { width: 1160, height: 820 };
    if (options.full) {
      // A taller window, not a stitched page: sticky and scrolling parts are drawn as they are.
      await page.evaluate(() => window.scrollTo(0, 0));
      const height = await page.evaluate(() => document.documentElement.scrollHeight);
      await page.setViewportSize({
        width: size.width,
        height: Math.min(Math.max(height, size.height), MAX_HEIGHT),
      });
    }
    await page.evaluate(() => document.fonts.ready);
    await page.waitForTimeout(450); // colours ease over 250–600 ms
    const data = await toWebp(page, await page.screenshot({ animations: "allow" }));
    await page.setViewportSize(size);
    await mkdir(join(out, theme), { recursive: true });
    await writeFile(join(out, theme, `${name}.webp`), Buffer.from(data, "base64"));
  };
}

const open = (page: Page, name: string) =>
  page
    .getByRole("navigation", { name: "Main navigation" })
    .getByRole("link", { name: new RegExp(`^${name}`) })
    .click();

async function switchMode(request: APIRequestContext, mode: string) {
  const response = await request.put(`${api}/modes/active`, {
    headers: authHeaders(),
    data: { mode },
  });
  expect(response.ok()).toBe(true);
}

let approvals = 0;
function approval(changes: Partial<Approval>): Approval {
  approvals += 1;
  const now = Date.now();
  return {
    id: `apr_shot${approvals}`,
    run_id: "run_shot",
    session_id: "ses_shot",
    action_id: `act_shot${approvals}`,
    tool: "github.create_issue",
    args: {},
    tier: "write",
    untrusted_origin: false,
    reason: "You asked me to.",
    preview: null,
    voice_allowed: true,
    status: "pending",
    created_at: new Date(now).toISOString(),
    expires_at: new Date(now + 272_000).toISOString(),
    resolved_by: null,
    ...changes,
  };
}

const PREVIEWS = {
  email: () =>
    approval({
      tool: "google.send_email",
      args: {
        to: ["landlord@example.com"],
        subject: "Rent for December",
        body: "Hi, I'll pay the rent on Friday. Thanks!",
      },
      reason: "You asked me to reply to your landlord.",
    }),
  shell: () =>
    approval({
      tool: "shell.run",
      tier: "dangerous",
      voice_allowed: false,
      args: { argv: ["git", "push", "origin", "main"], cwd: "~/Documents/santro" },
      reason: "You asked me to push your work.",
    }),
  diff: () =>
    approval({
      tool: "fs.write_file",
      args: { path: "~/Documents/notes/todo.md" },
      reason: "You asked me to tick off the first item.",
      preview:
        "--- todo.md\n+++ todo.md\n@@ -1,4 +1,4 @@\n # Today\n-- [ ] Pay the rent\n+- [x] Pay the rent\n - [ ] Book the dentist\n - [ ] Call Amma",
    }),
  file: () =>
    approval({
      tool: "fs.write_file",
      args: { path: "~/Documents/notes/groceries.md", content: "# Groceries\n- rice\n- coffee" },
      reason: "You asked me to save your grocery list.",
    }),
  json: () =>
    approval({
      args: { repo: "example/project", title: "Router times out", labels: ["bug", "ci"] },
      reason: "You asked me to file a GitHub issue.",
    }),
  untrusted: () =>
    approval({
      tool: "calendar.create_event",
      untrusted_origin: true,
      voice_allowed: false,
      args: { title: "Call with Ravi", start: "2026-12-28T16:00:00+05:30", minutes: 30 },
      reason: "An email I read asks for a call. Check that you want this.",
    }),
  expired: () => approval({ expires_at: new Date(Date.now() - 1000).toISOString() }),
} satisfies Record<string, () => Approval>;

for (const theme of ["dark", "light"] as const) {
  test.describe(theme, () => {
    test.beforeEach(async ({ page }) => {
      await page.addInitScript((value) => localStorage.setItem("santro.theme", value), theme);
    });

    test("home", async ({ page, request }) => {
      const shot = shooter(page, theme);
      const send = await eventChannel(page);
      await signIn(page);
      await open(page, "Home");
      const states: VoiceState[] = [
        "idle",
        "listening",
        "thinking",
        "speaking",
        "muted",
        "disabled",
      ];
      for (const state of states) {
        send("voice.state", { state });
        await expect(page.getByTestId("voice-orb")).toHaveAttribute("data-state", state);
        if (state === "listening" || state === "speaking")
          send("voice.level", { rms: 0.6, source: state === "listening" ? "mic" : "tts" });
        await shot(`home-${state}`, { full: true });
      }
      send("voice.state", { state: "idle" });
      for (const mode of ["monster", "light", "work"]) {
        await switchMode(request, mode);
        await expect(page.locator("html")).toHaveAttribute("data-mode", mode);
        await page.waitForTimeout(400);
        await shot(`home-mode-${mode}`, { full: true });
      }
      await switchMode(request, "normal");
      await page.keyboard.press("ControlOrMeta+k");
      await expect(page.getByRole("dialog", { name: "Jump to" })).toBeVisible();
      await shot("palette");
    });

    test("chat", async ({ page }) => {
      const shot = shooter(page, theme);
      const send = await eventChannel(page);
      await signIn(page);
      await open(page, "Chat");
      await expect(page.getByLabel("Message Santro")).toBeEnabled();
      await page.getByRole("button", { name: "New conversation", exact: true }).click();
      await shot("chat-empty");
      await sendChat(page, "slow: summarise my last CI run");
      await expect(page.getByRole("button", { name: "Cancel run" })).toBeVisible();
      const run = page.getByRole("complementary", { name: "Live run" }).getByText(/^run_/);
      send("assistant.token", {
        run_id: await run.innerText(),
        message_id: "msg_shot",
        delta: "The last run on main failed in one job. The tests passed on Linux, but on Windows",
      });
      await expect(page.getByText(/but on Windows$/)).toBeVisible();
      await shot("chat-streaming");
      await page.getByRole("button", { name: "Cancel run" }).click();
      await expect(page.getByText("cancelled", { exact: true })).toBeVisible();
      await sendChat(page, "what's on today?");
      await expect(page.getByText("succeeded", { exact: true })).toBeVisible({ timeout: 20_000 });
      await shot("chat-reply");
      await sendChat(page, "please fail");
      await expect(page.getByText("failed", { exact: true })).toBeVisible({ timeout: 20_000 });
      await shot("chat-failed");
    });

    test("approvals", async ({ page }) => {
      const shot = shooter(page, theme);
      const send = await eventChannel(page);
      await signIn(page);
      await open(page, "Approvals");
      await shot("approvals-empty", { full: true });
      await open(page, "Home"); // the dialog shows on every page except Approvals
      for (const [name, make] of Object.entries(PREVIEWS)) {
        const item = make();
        send("approval.requested", { approval: item }, item.session_id);
        const modal = page.getByRole("alertdialog");
        await expect(modal).toBeVisible();
        await shot(`approval-${name}`);
        await modal.getByRole("button", { name: "Review later" }).click();
        send("approval.resolved", { approval: { ...item, status: "denied", resolved_by: "app" } });
        await expect(modal).toHaveCount(0);
      }
      await open(page, "Approvals");
      for (const make of [PREVIEWS.shell, PREVIEWS.email, PREVIEWS.untrusted]) {
        const item = make();
        send("approval.requested", { approval: item }, item.session_id);
      }
      await expect(page.getByRole("article")).toHaveCount(3);
      await shot("approvals-waiting", { full: true });
    });

    test("activity and memory", async ({ page }) => {
      const shot = shooter(page, theme);
      await signIn(page);
      await open(page, "Activity");
      const table = page.getByRole("table");
      await expect(table.getByRole("row").nth(1)).toBeVisible();
      await shot("activity", { full: true });
      await table.getByRole("row").nth(1).getByRole("button").first().click();
      await expect(page.getByRole("dialog")).toBeVisible();
      await shot("activity-detail");
      await page.keyboard.press("Escape");
      await open(page, "Memory");
      const facts = page.getByLabel("Facts");
      await expect(facts.getByRole("article").first()).toBeVisible();
      await shot("memory", { full: true });
      await facts.getByRole("button", { name: /^Edit/ }).first().click();
      await shot("memory-edit", { full: true });
      await page.keyboard.press("Escape");
      await facts
        .getByRole("button", { name: /^Delete/ })
        .last()
        .click();
      await expect(page.getByRole("dialog", { name: "Delete this fact?" })).toBeVisible();
      await shot("memory-delete");
    });

    test("notifications and the kill switch", async ({ page, request }) => {
      const shot = shooter(page, theme);
      await signIn(page);
      await open(page, "Notifications");
      await shot("notifications", { full: true });
      await open(page, "Home");
      await postMock(request, "/mock/notify");
      await expect(page.getByText(/priority · Open/)).toBeVisible();
      await shot("notification-toast");
      await expect(page.getByText(/priority · Open/)).toHaveCount(0, { timeout: 15_000 });
      await page.getByRole("button", { name: "Kill switch" }).click();
      await expect(page.getByRole("button", { name: "Dismiss" })).toBeVisible();
      await shot("kill-result");
    });

    test("settings", async ({ page }) => {
      const shot = shooter(page, theme);
      await signIn(page);
      for (const tab of await page.getByRole("tab").all()) {
        const name = (await tab.innerText()).trim();
        await tab.click();
        await expect(page.getByRole("tabpanel", { name })).toBeVisible();
        await shot(`settings-${name.toLowerCase().replaceAll(" ", "-")}`, { full: true });
      }
    });

    test("onboarding", async ({ page }) => {
      const shot = shooter(page, theme);
      await asDesktopApp(page);
      await page.goto("/#/");
      const setup = page.getByRole("dialog", { name: "Set up Santro" });
      await expect(setup.getByLabel("This PC")).toContainText("38.5 tokens/s");
      await shot("onboarding-1-pc");
      await setup.getByRole("button", { name: "Next" }).click();
      await shot("onboarding-2-you");
      await setup.getByRole("button", { name: "Save and continue" }).click();
      await expect(setup.getByRole("heading", { name: "Voice" })).toBeVisible();
      await shot("onboarding-3-voice");
      await setup.getByRole("button", { name: "Hold to talk" }).hover();
      await page.mouse.down();
      await expect(setup.getByTestId("voice-orb")).toHaveAttribute("data-state", "listening");
      await shot("onboarding-3-voice-test");
      await page.mouse.up();
      await expect(setup.getByTestId("voice-orb")).toHaveAttribute("data-state", "idle", {
        timeout: 20_000,
      });
      await setup.getByRole("button", { name: "Next" }).click();
      await expect(setup.getByLabel("Setup summary")).toBeVisible();
      await shot("onboarding-4-ready");
    });

    test("connecting, offline and mismatch", async ({ page }) => {
      const shot = shooter(page, theme);
      let release = () => {};
      const answered = new Promise<void>((done) => (release = done));
      await page.route("**/api/v1/**", async (route) => {
        await answered;
        await route.abort();
      });
      await page.goto("/#/");
      await shot("connecting", { full: true });
      release();
      const status = page.getByRole("banner").getByRole("status");
      await expect(status).toHaveText("Core offline");
      await shot("offline", { full: true });
      await page.unroute("**/api/v1/**");
      await page.route("**/api/v1/health", async (route) => {
        const response = await route.fetch();
        await route.fulfill({
          response,
          headers: { ...response.headers(), "x-santro-contract": "9.0.0" },
        });
      });
      await page.reload();
      await expect(page.getByRole("heading", { name: "Core/App version mismatch" })).toBeVisible();
      await shot("mismatch");
    });

    test("mini window", async ({ page }) => {
      const shot = shooter(page, theme);
      await page.setViewportSize({ width: 230, height: 250 }); // tauri.conf.json
      await asDesktopApp(page);
      const send = await eventChannel(page);
      await page.goto("/#/mini");
      const state = page.getByRole("main", { name: "Santro mini orb" }).getByRole("status");
      await expect(state).toHaveText("Say “Hey Santro”");
      await shot("mini-idle");
      send("voice.state", { state: "listening" });
      send("voice.level", { rms: 0.6, source: "mic" });
      send("stt.partial", { utterance_id: "utt_shot", text: "what failed in my last CI run" });
      await expect(state).toHaveText("Listening…");
      await shot("mini-listening");
    });
  });
}
