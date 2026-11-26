import { describe, expect, it } from "vitest";
import { mapHotkey } from "../../src/features/hotkeys/mapHotkey";

describe("global hotkey mapper", () => {
  it("maps press-to-talk and kill shortcuts", () => {
    expect(
      mapHotkey({ ctrlKey: true, metaKey: false, altKey: true, code: "Space", key: " " }),
    ).toBe("ptt");
    expect(mapHotkey({ ctrlKey: true, metaKey: false, altKey: true, code: "KeyK", key: "k" })).toBe(
      "kill",
    );
    expect(mapHotkey({ ctrlKey: false, metaKey: true, altKey: true, code: "KeyS", key: "s" })).toBe(
      "toggle-window",
    );
  });

  it("keeps the command palette shortcut distinct", () => {
    expect(
      mapHotkey({ ctrlKey: true, metaKey: false, altKey: false, code: "KeyK", key: "k" }),
    ).toBe("command-palette");
    expect(
      mapHotkey({ ctrlKey: false, metaKey: false, altKey: false, code: "KeyK", key: "k" }),
    ).toBeNull();
  });
});
