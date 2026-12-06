// Mode colours on the page: the accent and orb palette become CSS custom properties. Accents are
// nudged until text in them meets WCAG AA (4.5:1) on the current theme's surface.
import type { VoiceMode } from "../../stores/mode";

type Rgb = [number, number, number];

export function parseHex(hex: string): Rgb {
  const value = hex.replace("#", "");
  return [0, 2, 4].map((at) => parseInt(value.slice(at, at + 2), 16)) as Rgb;
}

export function toHex([r, g, b]: Rgb): string {
  return `#${[r, g, b].map((c) => Math.round(c).toString(16).padStart(2, "0")).join("")}`;
}

function channel(value: number): number {
  const c = value / 255;
  return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
}

export function luminance(hex: string): number {
  const [r, g, b] = parseHex(hex).map(channel) as Rgb;
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

export function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x) as [number, number];
  return (hi + 0.05) / (lo + 0.05);
}

/** `color` mixed toward white (dark background) or black (light one) until it reaches 4.5:1. */
export function readableOn(color: string, background: string, ratio = 4.5): string {
  const target: Rgb = luminance(background) < 0.5 ? [255, 255, 255] : [0, 0, 0];
  const base = parseHex(color);
  for (let step = 0; step <= 20; step += 1) {
    const t = step / 20;
    const mixed = toHex(base.map((c, i) => c + ((target[i] ?? c) - c) * t) as Rgb);
    if (contrast(mixed, background) >= ratio) return mixed;
  }
  return toHex(target);
}

/** Black or white, whichever reads better on `color` (text on an accent-filled chip). */
export function inkFor(color: string): string {
  return contrast(color, "#000000") >= contrast(color, "#ffffff") ? "#000000" : "#ffffff";
}

export const SURFACES = { dark: "#0e1524", light: "#ffffff" } as const;

export function modeVariables(mode: VoiceMode, theme: "dark" | "light"): Record<string, string> {
  const accent = readableOn(mode.ui.accent, SURFACES[theme]);
  const [orb1, orb2, orb3] = mode.ui.orb_palette;
  return {
    "--mode-accent": accent,
    "--mode-accent-ink": inkFor(accent),
    "--orb-1": orb1 ?? accent,
    "--orb-2": orb2 ?? accent,
    "--orb-3": orb3 ?? accent,
  };
}

export function applyModeTheme(mode: VoiceMode | null, theme: "dark" | "light") {
  const root = document.documentElement;
  if (!mode) {
    delete root.dataset.mode;
    for (const name of ["--mode-accent", "--mode-accent-ink", "--orb-1", "--orb-2", "--orb-3"])
      root.style.removeProperty(name);
    return;
  }
  root.dataset.mode = mode.id;
  for (const [name, value] of Object.entries(modeVariables(mode, theme)))
    root.style.setProperty(name, value);
}
