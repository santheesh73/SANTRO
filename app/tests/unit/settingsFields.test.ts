import { describe, expect, it } from "vitest";
import {
  SECTIONS,
  groupsFor,
  sectionSchema,
  serverFieldErrors,
} from "../../src/features/settings/fields";
import type { FieldSpec, SectionKey, Settings } from "../../src/features/settings/fields";
import { voiceLabel } from "../../src/features/settings/SectionForm";

// Typed as the generated Settings: if the contract adds or renames a field, this stops compiling.
const sample: Settings = {
  user: {
    name: "Santheesh",
    city: "Coimbatore",
    latitude: 11.0,
    longitude: 76.96,
    timezone: "Asia/Kolkata",
  },
  profile: "balanced",
  models: {
    main: "qwen3:8b",
    router: "qwen3:1.7b",
    embed: "bge-m3",
    stt: "small",
    tts: "kokoro",
    tts_voice: "bm_george",
  },
  cloud: { enabled: false, provider: null, model: null, use_for: ["planning"] },
  voice: {
    enabled: true,
    wakeword: "hey_santro",
    sensitivity: 0.5,
    barge_in: true,
    ptt_only: false,
    input_device: null,
    output_device: null,
  },
  quiet_hours: { enabled: true, start: "23:00", end: "07:00" },
  briefs: {
    morning_enabled: true,
    morning_time: "08:00",
    evening_enabled: false,
    evening_time: "21:00",
    sections: ["weather", "calendar"],
  },
  telegram: { enabled: false, allowed_chat_id: null },
  watchers: {
    github_ci: { enabled: false, repos: [], interval_s: 300 },
    email_vip: { enabled: false, senders: [], interval_s: 300 },
    calendar: { enabled: false, lead_minutes: 10 },
    jobs: {
      enabled: false,
      feeds: [],
      keywords: ["GenAI"],
      locations: ["Remote"],
      interval_s: 3600,
    },
  },
  ingest: { folders: [] },
  fs: { allowed_roots: ["~/Documents"] },
  shell: { allowlist: ["git"] },
  modes: {
    active: "normal",
    confirm_on_switch: true,
    earcons: true,
    auto_switch: { enabled: false, rules: [] },
  },
};

function field(section: SectionKey, path: string): FieldSpec {
  const found = groupsFor(section)
    .flatMap((group) => group.fields)
    .find((spec) => spec.path.join(".") === path);
  if (!found) throw new Error(`no field ${section}.${path}`);
  return found;
}

function formValue(section: SectionKey): unknown {
  return section === "profile" ? { value: sample.profile } : sample[section];
}

describe("settings fields from the contract schema", () => {
  it("covers every Settings section exactly once", () => {
    expect(SECTIONS.map((s) => s.key).sort()).toEqual(Object.keys(sample).sort());
  });

  it("derives the right control for each kind of field", () => {
    expect(field("user", "latitude")).toMatchObject({
      kind: "number",
      nullable: true,
      min: -90,
      max: 90,
    });
    expect(field("telegram", "allowed_chat_id")).toMatchObject({ kind: "integer", nullable: true });
    expect(field("voice", "sensitivity")).toMatchObject({ kind: "number", min: 0, max: 1 });
    expect(field("voice", "wakeword")).toMatchObject({ kind: "enum", options: ["hey_santro"] });
    expect(field("voice", "input_device").kind).toBe("device");
    expect(field("cloud", "provider")).toMatchObject({ kind: "enum", nullable: true });
    expect(field("cloud", "use_for")).toMatchObject({
      kind: "enum-list",
      options: ["planning", "long_context"],
    });
    expect(field("quiet_hours", "start").kind).toBe("time");
    expect(field("briefs", "morning_time").kind).toBe("time");
    expect(field("briefs", "sections").kind).toBe("ordered-list");
    expect(field("shell", "allowlist").kind).toBe("list");
    expect(field("watchers", "github_ci.interval_s")).toMatchObject({ kind: "integer", min: 30 });
    expect(field("profile", "").kind).toBe("enum");
  });

  it("groups nested objects (watchers)", () => {
    expect(groupsFor("watchers").map((g) => g.label)).toEqual([
      "GitHub CI",
      "VIP email",
      "Calendar",
      "Job feeds",
    ]);
  });

  it("accepts every valid section and rejects bad values", () => {
    const github = sample.watchers?.github_ci;
    if (!github) throw new Error("sample has no github_ci watcher");
    for (const { key } of SECTIONS) {
      expect(sectionSchema(key).safeParse(formValue(key)).success, key).toBe(true);
    }
    const bad = [
      ["quiet_hours", { ...sample.quiet_hours, start: "25:00" }],
      ["voice", { ...sample.voice, sensitivity: 2 }],
      ["user", { ...sample.user, latitude: Number.NaN }],
      ["watchers", { ...sample.watchers, github_ci: { ...github, interval_s: 5 } }],
      ["telegram", { ...sample.telegram, allowed_chat_id: 1.5 }],
      ["user", { ...sample.user, name: "  " }],
    ] as const;
    for (const [section, value] of bad) {
      expect(sectionSchema(section).safeParse(value).success, section).toBe(false);
    }
  });

  it("maps server validation errors to form fields", () => {
    const details = [
      { loc: ["body", "watchers", "github_ci", "interval_s"], msg: "too small", type: "x" },
      { loc: ["body", "user", "timezone"], msg: "unknown zone", type: "x" },
    ];
    expect(serverFieldErrors("watchers", details)).toEqual([
      { name: "github_ci.interval_s", message: "too small" },
    ]);
    expect(serverFieldErrors("profile", [{ loc: ["body", "profile"], msg: "bad" }])).toEqual([
      { name: "value", message: "bad" },
    ]);
    expect(serverFieldErrors("user", "not a list")).toEqual([]);
  });
});

describe("the reply voice", () => {
  it("is a voice picker, not free text", () => {
    const field = groupsFor("models")[0]?.fields.find((f) => f.name === "tts_voice");
    expect(field).toMatchObject({ kind: "voice", label: "Voice" });
    expect(field?.help).toContain("female voice");
  });

  it("labels each voice with its gender, accent and whether it is downloaded", () => {
    const emma = {
      id: "bf_emma",
      name: "Emma",
      gender: "female",
      accent: "British",
      language: "en-GB",
      engine: "kokoro",
      installed: true,
      current: false,
    } as const;
    expect(voiceLabel(emma)).toBe("Emma — female, British");
    expect(voiceLabel({ ...emma, installed: false })).toBe(
      "Emma — female, British (not downloaded)",
    );
    expect(voiceLabel({ ...emma, name: "my_voice", gender: null, accent: null })).toBe("my_voice");
  });
});
