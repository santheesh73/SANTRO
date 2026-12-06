import { afterEach, describe, expect, it } from "vitest";
import type { SantroEvent } from "../../src/api/events";
import { storedBindings } from "../../src/desktop/prefs";
import {
  DEFAULT_BINDINGS,
  mapHotkey,
  validateBindings,
} from "../../src/features/hotkeys/mapHotkey";
import { fullModeSettings, ruleProblem } from "../../src/features/modes/VoiceModesTab";
import {
  SURFACES,
  applyModeTheme,
  contrast,
  inkFor,
  modeVariables,
  readableOn,
} from "../../src/features/modes/theme";
import { dispatchCoreEvent } from "../../src/stores/connection";
import { nextMode, resetMode, useMode } from "../../src/stores/mode";
import { allModes, lightMode, monsterMode, normalMode, workMode } from "./fixtures/modes";

const key = (code: string, mods: { ctrl?: boolean; alt?: boolean; shift?: boolean } = {}) => ({
  code,
  key: code.replace(/^(Key|Digit)/, "").toLowerCase(),
  ctrlKey: Boolean(mods.ctrl),
  metaKey: false,
  altKey: Boolean(mods.alt),
  shiftKey: Boolean(mods.shift),
});

afterEach(() => {
  resetMode();
  applyModeTheme(null, "dark");
});

describe("mode colours", () => {
  it("keep every preset accent at WCAG AA on both themes", () => {
    for (const mode of allModes) {
      for (const theme of ["dark", "light"] as const) {
        const vars = modeVariables(mode, theme);
        const accent = vars["--mode-accent"] ?? "";
        expect(contrast(accent, SURFACES[theme]), `${mode.id} ${theme}`).toBeGreaterThanOrEqual(
          4.5,
        );
        expect(contrast(vars["--mode-accent-ink"] ?? "", accent)).toBeGreaterThanOrEqual(4.5);
      }
    }
  });

  it("only changes accents that need it", () => {
    expect(readableOn("#22d3ee", SURFACES.dark)).toBe("#22d3ee");
    expect(contrast(readableOn("#22d3ee", SURFACES.light), SURFACES.light)).toBeGreaterThanOrEqual(
      4.5,
    );
    expect(inkFor("#ffffff")).toBe("#000000");
    expect(inkFor("#000000")).toBe("#ffffff");
  });

  it("applies and clears the variables on the page", () => {
    applyModeTheme(monsterMode, "dark");
    const root = document.documentElement;
    expect(root.dataset.mode).toBe("monster");
    expect(root.style.getPropertyValue("--orb-1")).toBe("#ef4444");
    applyModeTheme(null, "dark");
    expect(root.dataset.mode).toBeUndefined();
    expect(root.style.getPropertyValue("--orb-1")).toBe("");
  });
});

describe("mode store", () => {
  it("follows hello and mode.changed", () => {
    useMode.getState().setModes(allModes);
    const changed: SantroEvent = {
      v: 1,
      id: "evt_1",
      ts: "2026-12-06T10:00:00Z",
      session_id: null,
      type: "mode.changed",
      data: { previous: "normal", mode: { ...workMode, tagline: "edited" }, source: "voice" },
    };
    dispatchCoreEvent(changed);
    expect(useMode.getState().active?.id).toBe("work");
    expect(useMode.getState().modes.find((m) => m.id === "work")?.tagline).toBe("edited");
  });

  it("cycles through modes that can speak here", () => {
    const modes = [normalMode, { ...monsterMode, available: false }, lightMode, workMode];
    expect(nextMode(modes, "normal")?.id).toBe("light");
    expect(nextMode(modes, "work")?.id).toBe("normal");
    expect(nextMode(modes, undefined)?.id).toBe("normal");
    expect(nextMode([], "normal")).toBeUndefined();
  });
});

describe("mode hotkeys", () => {
  it("maps Ctrl+Alt+M and Ctrl+Alt+1–4", () => {
    expect(mapHotkey(key("KeyM", { ctrl: true, alt: true }))).toBe("next-mode");
    expect(mapHotkey(key("Digit1", { ctrl: true, alt: true }))).toBe("mode-1");
    expect(mapHotkey(key("Digit4", { ctrl: true, alt: true }))).toBe("mode-4");
    expect(mapHotkey(key("Digit5", { ctrl: true, alt: true }))).toBeNull();
    expect(mapHotkey(key("Digit1", { ctrl: true }))).toBeNull();
  });

  it("keeps the fixed mode keys free and migrates old bindings", () => {
    const clash = { ...DEFAULT_BINDINGS, kill: "CommandOrControl+Alt+2" };
    expect(validateBindings(clash).kill).toMatch(/voice modes/);
    const saved = {
      ptt: "CommandOrControl+Alt+Space",
      kill: "CommandOrControl+Shift+F9",
      toggleWindow: "CommandOrControl+Alt+S",
    };
    expect(storedBindings(saved)).toEqual({ ...saved, nextMode: "CommandOrControl+Alt+M" });
  });
});

describe("auto-switch rules", () => {
  const ids = ["normal", "work"];
  const rule = { mode: "work", days: ["mon" as const], start: "09:00", end: "18:00" };

  it("explains what the core would refuse", () => {
    expect(ruleProblem(rule, ids)).toBe("");
    expect(ruleProblem({ ...rule, mode: "pirate" }, ids)).toMatch(/mode/);
    expect(ruleProblem({ ...rule, days: [] }, ids)).toMatch(/day/);
    expect(ruleProblem({ ...rule, end: "25:00" }, ids)).toMatch(/HH:MM/);
    expect(ruleProblem({ ...rule, end: "09:00" }, ids)).toMatch(/differ/);
  });

  it("fills defaults the schema marks optional", () => {
    expect(fullModeSettings(undefined)).toEqual({
      active: "normal",
      confirm_on_switch: true,
      earcons: true,
      auto_switch: { enabled: false, rules: [] },
    });
  });
});
