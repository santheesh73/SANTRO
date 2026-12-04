import { describe, expect, it } from "vitest";
import {
  DEFAULT_BINDINGS,
  acceleratorFromEvent,
  formatAccelerator,
  mapHotkey,
  matchesAccelerator,
  parseAccelerator,
  releasesAccelerator,
  validateBindings,
} from "../../src/features/hotkeys/mapHotkey";
import { storedBindings } from "../../src/desktop/prefs";

const key = (
  code: string,
  mods: Partial<Record<"ctrl" | "meta" | "alt" | "shift", boolean>> = {},
  name?: string,
) => ({
  code,
  key:
    name ?? (code.startsWith("Key") ? code.slice(3).toLowerCase() : code === "Space" ? " " : code),
  ctrlKey: Boolean(mods.ctrl),
  metaKey: Boolean(mods.meta),
  altKey: Boolean(mods.alt),
  shiftKey: Boolean(mods.shift),
});

describe("hotkey mapper", () => {
  it("maps the default push-to-talk, kill and show/hide shortcuts", () => {
    expect(mapHotkey(key("Space", { ctrl: true, alt: true }))).toBe("ptt");
    expect(mapHotkey(key("KeyK", { ctrl: true, alt: true }))).toBe("kill");
    expect(mapHotkey(key("KeyS", { meta: true, alt: true }))).toBe("toggle-window");
  });

  it("keeps the command palette distinct and ignores plain keys", () => {
    expect(mapHotkey(key("KeyK", { ctrl: true }))).toBe("command-palette");
    expect(mapHotkey(key("KeyK"))).toBeNull();
    expect(mapHotkey(key("KeyK", { ctrl: true, alt: true, shift: true }))).toBeNull();
  });

  it("follows custom bindings", () => {
    const bindings = { ...DEFAULT_BINDINGS, kill: "CommandOrControl+Shift+F9" };
    expect(mapHotkey(key("F9", { ctrl: true, shift: true }), bindings)).toBe("kill");
    expect(mapHotkey(key("KeyK", { ctrl: true, alt: true }), bindings)).toBeNull();
  });

  it("records accelerators from key presses", () => {
    expect(acceleratorFromEvent(key("Space", { ctrl: true, alt: true }))).toBe(
      "CommandOrControl+Alt+Space",
    );
    expect(acceleratorFromEvent(key("Digit7", { alt: true, shift: true }))).toBe("Alt+Shift+7");
    expect(acceleratorFromEvent(key("ArrowUp", { meta: true }))).toBe("CommandOrControl+Up");
    expect(acceleratorFromEvent(key("KeyA"))).toBeNull(); // needs Ctrl/Cmd or Alt
    expect(acceleratorFromEvent(key("ControlLeft", { ctrl: true }, "Control"))).toBeNull();
    expect(acceleratorFromEvent(key("Backquote", { ctrl: true }))).toBeNull();
  });

  it("parses, matches and formats accelerators per platform", () => {
    expect(parseAccelerator("Cmd+Option+P")).toEqual({
      ctrl: true,
      alt: true,
      shift: false,
      key: "P",
    });
    expect(parseAccelerator("Hyper+X")).toBeNull();
    expect(matchesAccelerator("CmdOrCtrl+Alt+K", key("KeyK", { meta: true, alt: true }))).toBe(
      true,
    );
    expect(formatAccelerator(DEFAULT_BINDINGS.ptt, false)).toBe("Ctrl+Alt+Space");
    expect(formatAccelerator(DEFAULT_BINDINGS.ptt, true)).toBe("⌘⌥Space");
    expect(formatAccelerator("Alt+Shift+F5", false)).toBe("Alt+Shift+F5");
  });

  it("ends a hold when any key of the combo is released", () => {
    const ptt = DEFAULT_BINDINGS.ptt;
    expect(releasesAccelerator(ptt, key("Space"))).toBe(true);
    expect(releasesAccelerator(ptt, key("ControlLeft", {}, "Control"))).toBe(true);
    expect(releasesAccelerator(ptt, key("AltLeft", {}, "Alt"))).toBe(true);
    expect(releasesAccelerator(ptt, key("KeyQ"))).toBe(false);
    expect(releasesAccelerator(ptt, key("ShiftLeft", {}, "Shift"))).toBe(false);
  });

  it("validates bindings: a modifier each, and no duplicates", () => {
    expect(validateBindings(DEFAULT_BINDINGS)).toEqual({});
    const clash = { ...DEFAULT_BINDINGS, kill: "Ctrl+Alt+Space" };
    expect(validateBindings(clash).kill).toContain("Hold to talk");
    expect(
      validateBindings({ ...DEFAULT_BINDINGS, toggleWindow: "Shift+S" }).toggleWindow,
    ).toBeTruthy();
  });

  it("falls back to defaults for missing or invalid stored bindings", () => {
    expect(storedBindings(undefined)).toEqual(DEFAULT_BINDINGS);
    expect(storedBindings({ ptt: "x" })).toEqual(DEFAULT_BINDINGS);
    const custom = { ...DEFAULT_BINDINGS, kill: "Alt+F12" };
    expect(storedBindings(custom)).toEqual(custom);
    expect(storedBindings({ ...DEFAULT_BINDINGS, kill: DEFAULT_BINDINGS.ptt })).toEqual(
      DEFAULT_BINDINGS,
    );
  });
});
