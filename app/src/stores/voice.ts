import { create } from "zustand";
import type { VoiceStatus } from "../api/events";

type Voice = {
  status: VoiceStatus;
  level: number;
};

const disconnected: Voice = {
  status: { running: false, state: "disabled", available: false, reason: null },
  level: 0,
};

export const useVoice = create<Voice>(() => disconnected);

export function resetVoice() {
  useVoice.setState(disconnected);
}
