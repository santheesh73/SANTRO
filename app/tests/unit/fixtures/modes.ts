import type { components } from "../../../src/api/schema";

type VoiceModeInfo = components["schemas"]["VoiceModeInfo"];

const fx = {
  pitch_semitones: 0,
  gain_db: 0,
  low_shelf_db: 0,
  high_shelf_db: 0,
  compressor: false,
  reverb_mix: 0,
  drive_db: 0,
};

function mode(id: string, name: string, accent: string, icon: string): VoiceModeInfo {
  return {
    id,
    name,
    tagline: `${name} tagline`,
    builtin: true,
    overridden: false,
    tts: { engine: "kokoro", voice: "bm_george", speed: 1 },
    fx,
    ui: { accent, orb_palette: [accent, "#0f172a", "#e2e8f0"], icon },
    available: true,
    warnings: [],
  };
}

export const normalMode = mode("normal", "Normal", "#22d3ee", "circle");
export const monsterMode = mode("monster", "Monster", "#ef4444", "flame");
export const lightMode = mode("light", "Light", "#f472b6", "sun");
export const workMode = mode("work", "Work", "#60a5fa", "briefcase");
export const allModes = [normalMode, monsterMode, lightMode, workMode];
