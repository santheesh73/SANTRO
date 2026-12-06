// Desktop preferences: hotkey bindings and desktop alerts (persisted with the Tauri store).
import { z } from "zod";
import { create } from "zustand";
import { DEFAULT_BINDINGS, validateBindings } from "../features/hotkeys/mapHotkey";
import type { HotkeyBindings } from "../features/hotkeys/mapHotkey";
import { readPreference, writePreference } from "./bridge";

const bindingsSchema = z.object({
  ptt: z.string(),
  kill: z.string(),
  toggleWindow: z.string(),
  // Added with voice modes: bindings saved before it keep working.
  nextMode: z.string().default(DEFAULT_BINDINGS.nextMode),
});

type Prefs = {
  loaded: boolean;
  bindings: HotkeyBindings;
  nativeAlerts: boolean;
  /** Accelerators the OS refused to register (used by another app). */
  refused: string[];
  load: () => Promise<void>;
  saveBindings: (bindings: HotkeyBindings) => Promise<void>;
  setNativeAlerts: (on: boolean) => Promise<void>;
  setRefused: (refused: string[]) => void;
};

/** Stored bindings if they're complete and valid, else the defaults. */
export function storedBindings(raw: unknown): HotkeyBindings {
  const parsed = bindingsSchema.safeParse(raw);
  if (!parsed.success) return DEFAULT_BINDINGS;
  return Object.keys(validateBindings(parsed.data)).length ? DEFAULT_BINDINGS : parsed.data;
}

export const usePrefs = create<Prefs>((set) => ({
  loaded: false,
  bindings: DEFAULT_BINDINGS,
  nativeAlerts: false,
  refused: [],
  load: async () => {
    const [bindings, alerts, legacy] = await Promise.all([
      readPreference<unknown>("hotkeys"),
      readPreference<boolean>("nativeAlerts"),
      // C4's browser toggle, kept so it doesn't silently switch off.
      Promise.resolve(localStorage.getItem("santro.desktop-notifications") === "enabled"),
    ]);
    set({ loaded: true, bindings: storedBindings(bindings), nativeAlerts: alerts ?? legacy });
  },
  saveBindings: async (bindings) => {
    set({ bindings });
    await writePreference("hotkeys", bindings);
  },
  setNativeAlerts: async (on) => {
    set({ nativeAlerts: on });
    await writePreference("nativeAlerts", on);
  },
  setRefused: (refused) => set({ refused }),
}));
