import { beforeEach, describe, expect, it } from "vitest";
import {
  hardwareSummary,
  isTimezone,
  localTime,
  parseBenchmark,
  profileAdvice,
  useOnboarding,
} from "../../src/features/onboarding/setup";

const sample = {
  created_at: "2026-11-22T13:20:05Z",
  os: "windows",
  os_version: "11",
  cpu: "AMD Ryzen 7 5800H",
  cpu_cores: 8,
  ram_gb: 16,
  gpu: { name: "NVIDIA RTX 3060 Laptop", vram_gb: 6, vendor: "nvidia" },
  ollama_installed: true,
  ollama_tokens_per_s: 38.5,
  recommended_profile: "balanced",
};

describe("parseBenchmark", () => {
  it("accepts the contract §9 example and ignores extra keys", () => {
    const state = parseBenchmark(JSON.stringify({ ...sample, extra: "diagnostic" }));
    expect(state).toMatchObject({ kind: "ok", benchmark: { recommended_profile: "balanced" } });
  });

  it("defaults a missing speed to null and allows no GPU", () => {
    const rest: Record<string, unknown> = { ...sample, gpu: null };
    delete rest.ollama_tokens_per_s;
    const state = parseBenchmark(JSON.stringify(rest));
    expect(state.kind === "ok" && state.benchmark.ollama_tokens_per_s).toBeNull();
  });

  it("reports a missing file, bad JSON and bad fields", () => {
    expect(parseBenchmark(null)).toEqual({ kind: "missing" });
    expect(parseBenchmark("  ")).toEqual({ kind: "missing" });
    expect(parseBenchmark("{nope")).toMatchObject({ kind: "error" });
    const bad = parseBenchmark(JSON.stringify({ ...sample, recommended_profile: "ultra" }));
    expect(bad).toMatchObject({
      kind: "error",
      message: expect.stringContaining("recommended_profile"),
    });
  });
});

describe("profile advice", () => {
  it("agrees, suggests a bigger profile, or warns about a slow one", () => {
    expect(profileAdvice("balanced", "balanced")?.tone).toBe("ok");
    expect(profileAdvice("lite", "turbo")?.text).toContain("can run the turbo profile");
    expect(profileAdvice("turbo", "lite")?.text).toContain("may be slow");
    expect(profileAdvice(undefined, "lite")).toBeNull();
  });
});

describe("hardware summary", () => {
  it("names the GPU and its memory", () => {
    expect(hardwareSummary(parseOk(sample))).toBe(
      "AMD Ryzen 7 5800H · 8 cores · 16 GB RAM · NVIDIA RTX 3060 Laptop (6 GB)",
    );
    expect(hardwareSummary(parseOk({ ...sample, gpu: null }))).toContain("no dedicated GPU");
  });
});

describe("time zones", () => {
  it("checks IANA names and shows the local time", () => {
    expect(isTimezone("Asia/Kolkata")).toBe(true);
    expect(isTimezone("Mars/Olympus")).toBe(false);
    expect(isTimezone("")).toBe(false);
    expect(localTime("Asia/Kolkata", new Date("2026-11-29T05:00:00Z"))).toBe("10:30");
    expect(localTime("nope")).toBe("");
  });
});

describe("done flag", () => {
  beforeEach(() => localStorage.clear());

  it("persists finishing and reopening", () => {
    useOnboarding.getState().finish();
    expect(useOnboarding.getState().done).toBe(true);
    expect(localStorage.getItem("santro.onboarding.done")).toBe("yes");
    useOnboarding.getState().reopen();
    expect(useOnboarding.getState().done).toBe(false);
    expect(localStorage.getItem("santro.onboarding.done")).toBeNull();
  });
});

function parseOk(raw: object) {
  const state = parseBenchmark(JSON.stringify(raw));
  if (state.kind !== "ok") throw new Error(state.kind);
  return state.benchmark;
}
