import { create } from "zustand";
import type { VoiceModeInfo } from "../api/events";

export type VoiceMode = VoiceModeInfo;

type ModeState = {
  /** The active mode (from `hello`, then every `mode.changed`); null until connected. */
  active: VoiceMode | null;
  /** Every mode, from `GET /modes`, kept fresh by `mode.changed`. */
  modes: VoiceMode[];
  setActive: (mode: VoiceMode) => void;
  setModes: (modes: VoiceMode[]) => void;
};

export const useMode = create<ModeState>((set) => ({
  active: null,
  modes: [],
  setActive: (mode) =>
    set(({ modes }) => ({
      active: mode,
      modes: modes.some((m) => m.id === mode.id)
        ? modes.map((m) => (m.id === mode.id ? mode : m))
        : modes,
    })),
  setModes: (modes) => set({ modes }),
}));

export function resetMode() {
  useMode.setState({ active: null, modes: [] });
}

/** The mode after `current` among those that can speak here (for Ctrl+Alt+M and "next mode"). */
export function nextMode(modes: VoiceMode[], current: string | undefined): VoiceMode | undefined {
  const usable = modes.filter((mode) => mode.available);
  if (!usable.length) return undefined;
  const index = usable.findIndex((mode) => mode.id === current);
  return usable[(index + 1) % usable.length];
}
