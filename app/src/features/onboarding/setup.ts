// First-run setup: the pure parts (benchmark parsing, timezone checks, profile advice, and the
// "is setup done" flag), kept out of the component so they can be unit-tested.
import { invoke, isTauri } from "@tauri-apps/api/core";
import { z } from "zod";
import { create } from "zustand";
import type { components } from "../../api/schema";

export type Benchmark = components["schemas"]["Benchmark"];
export type Profile = Benchmark["recommended_profile"];

const PROFILES = ["turbo", "balanced", "lite"] as const satisfies readonly Profile[];

const benchmarkSchema = z.object({
  created_at: z.string(),
  os: z.string(),
  os_version: z.string(),
  cpu: z.string(),
  cpu_cores: z.number().int().min(1),
  ram_gb: z.number().min(0),
  gpu: z.object({ name: z.string(), vram_gb: z.number().min(0), vendor: z.string() }).nullable(),
  ollama_installed: z.boolean(),
  ollama_tokens_per_s: z.number().nullable().default(null),
  recommended_profile: z.enum(PROFILES),
}) satisfies z.ZodType<Benchmark, unknown>;

export type BenchmarkState =
  | { kind: "loading" }
  | { kind: "ok"; benchmark: Benchmark }
  | { kind: "missing" } // the app runs, but scripts/benchmark.py hasn't
  | { kind: "browser" } // a plain browser can't read ~/.santro (dev mode)
  | { kind: "error"; message: string };

/** Parse the text of ``benchmark.json`` (contract §9). Extra keys are ignored. */
export function parseBenchmark(raw: string | null): BenchmarkState {
  if (raw == null || raw.trim() === "") return { kind: "missing" };
  let json: unknown;
  try {
    json = JSON.parse(raw);
  } catch {
    return { kind: "error", message: "benchmark.json isn't valid JSON. Run the benchmark again." };
  }
  const parsed = benchmarkSchema.safeParse(json);
  if (!parsed.success) {
    const first = parsed.error.issues[0];
    const where = first?.path.join(".") || "file";
    return { kind: "error", message: `benchmark.json has an unexpected ${where}. Run it again.` };
  }
  return { kind: "ok", benchmark: parsed.data };
}

/** Read ``SANTRO_HOME/benchmark.json`` through the Tauri shell. */
export async function loadBenchmark(): Promise<BenchmarkState> {
  if (!isTauri()) return { kind: "browser" };
  try {
    return parseBenchmark(await invoke<string | null>("get_benchmark"));
  } catch (error) {
    return { kind: "error", message: error instanceof Error ? error.message : String(error) };
  }
}

export function hardwareSummary(benchmark: Benchmark): string {
  const gpu = benchmark.gpu
    ? benchmark.gpu.vram_gb > 0
      ? `${benchmark.gpu.name} (${benchmark.gpu.vram_gb} GB)`
      : benchmark.gpu.name
    : "no dedicated GPU";
  return `${benchmark.cpu} · ${benchmark.cpu_cores} cores · ${benchmark.ram_gb} GB RAM · ${gpu}`;
}

/** What to say about the active profile versus the benchmark's recommendation. */
export function profileAdvice(
  active: Profile | undefined,
  recommended: Profile | undefined,
): { tone: "ok" | "info"; text: string } | null {
  if (!active || !recommended) return null;
  if (active === recommended) {
    return {
      tone: "ok",
      text: `Santro is using the ${active} profile, as recommended for this PC.`,
    };
  }
  const faster = PROFILES.indexOf(recommended) < PROFILES.indexOf(active);
  return {
    tone: "info",
    text: faster
      ? `This PC can run the ${recommended} profile (bigger, smarter models). Santro is on ${active}.`
      : `The ${recommended} profile is recommended for this PC; ${active} may be slow here.`,
  };
}

export function timezones(): string[] {
  try {
    return Intl.supportedValuesOf("timeZone");
  } catch {
    return [];
  }
}

/** A valid IANA name? (Asks the browser's own time zone database.) */
export function isTimezone(value: string): boolean {
  if (!value.trim()) return false;
  try {
    new Intl.DateTimeFormat("en", { timeZone: value.trim() });
    return true;
  } catch {
    return false;
  }
}

/** The time right now in ``timezone``, e.g. "14:05", or "" if it isn't valid. */
export function localTime(timezone: string, now = new Date()): string {
  if (!isTimezone(timezone)) return "";
  return new Intl.DateTimeFormat("en-GB", {
    timeZone: timezone.trim(),
    hour: "2-digit",
    minute: "2-digit",
  }).format(now);
}

/** Microphone level that counts as "we heard you" (RMS 0..1, contract §5 voice.level). */
export const HEARD_LEVEL = 0.05;
export const WAKE_TIMEOUT_S = 30;

// ----------------------------------------------------------------------------- done flag

const DONE_KEY = "santro.onboarding.done";

function readDone(): boolean {
  try {
    return localStorage.getItem(DONE_KEY) === "yes";
  } catch {
    return false;
  }
}

type OnboardingStore = { done: boolean; finish: () => void; reopen: () => void };

export const useOnboarding = create<OnboardingStore>((set) => ({
  done: readDone(),
  finish: () => {
    try {
      localStorage.setItem(DONE_KEY, "yes");
    } catch {
      // Private mode: setup shows again next launch, which is harmless.
    }
    set({ done: true });
  },
  reopen: () => {
    try {
      localStorage.removeItem(DONE_KEY);
    } catch {
      // ignore
    }
    set({ done: false });
  },
}));
