// Turns the contract's Settings schema (generated into src/api/settings-schema.ts) into form fields
// and zod validators, so the Settings screen can never drift from the contract.
import { z } from "zod";
import { settingsSchema } from "../../api/settings-schema";
import type { components } from "../../api/schema";

export type Settings = components["schemas"]["Settings"];
export type SectionKey = keyof Settings;

type JsonSchema = {
  type?: string;
  enum?: readonly unknown[];
  const?: unknown;
  anyOf?: readonly JsonSchema[];
  items?: JsonSchema;
  properties?: Record<string, JsonSchema>;
  minimum?: number;
  maximum?: number;
  title?: string;
};

export type FieldKind =
  | "boolean"
  | "text"
  | "number"
  | "integer"
  | "time"
  | "enum"
  | "enum-list"
  | "list"
  | "ordered-list"
  | "device"
  | "voice";

export type FieldSpec = {
  /** Path inside the section, e.g. ["github_ci", "repos"] in "watchers". */
  path: string[];
  name: string;
  label: string;
  kind: FieldKind;
  nullable: boolean;
  min?: number;
  max?: number;
  options?: readonly string[];
  help?: string;
};

export type FieldGroup = { path: string[]; label: string; fields: FieldSpec[] };

export const SECTIONS: { key: SectionKey; label: string; description: string }[] = [
  { key: "user", label: "You", description: "Your name and where you are (weather, times)." },
  { key: "profile", label: "Profile", description: "How much of your hardware Santro uses." },
  { key: "models", label: "Models", description: "Local Ollama and speech models." },
  { key: "voice", label: "Voice", description: "Wake word, microphone and speaker." },
  { key: "cloud", label: "Cloud", description: "Optional Gemini for big planning jobs." },
  {
    key: "quiet_hours",
    label: "Quiet hours",
    description: "When Santro stays silent (except high priority).",
  },
  { key: "briefs", label: "Briefs", description: "Morning and evening summaries." },
  { key: "telegram", label: "Telegram", description: "Reach Santro from your phone." },
  { key: "watchers", label: "Watchers", description: "What Santro keeps an eye on for you." },
  { key: "ingest", label: "Memory folders", description: "Folders indexed into memory." },
  { key: "fs", label: "File access", description: "The only folders file tools may touch." },
  { key: "shell", label: "Shell", description: "Programs shell commands may run." },
  {
    key: "modes",
    label: "Voice modes",
    description: "How Santro sounds and words things. What it may do never changes.",
  },
];

const LABELS: Record<string, string> = {
  "user.city": "City",
  "user.latitude": "Latitude",
  "user.longitude": "Longitude",
  "user.timezone": "Time zone (IANA, e.g. Asia/Kolkata)",
  "models.main": "Main model",
  "models.router": "Router model (“rules” = no model)",
  "models.embed": "Embedding model",
  "models.stt": "Speech-to-text model",
  "models.tts": "Text-to-speech engine",
  "models.tts_voice": "Voice",
  "voice.enabled": "Voice on",
  "voice.wakeword": "Wake word",
  "voice.barge_in": "Interrupt Santro with the wake word",
  "voice.ptt_only": "Push-to-talk only (no wake word)",
  "voice.input_device": "Microphone",
  "voice.output_device": "Speaker",
  "cloud.enabled": "Use cloud",
  "cloud.use_for": "Use cloud for",
  "briefs.morning_enabled": "Morning brief",
  "briefs.morning_time": "Morning brief at",
  "briefs.evening_enabled": "Evening brief",
  "briefs.evening_time": "Evening brief at",
  "briefs.sections": "Sections, in order",
  "telegram.allowed_chat_id": "Allowed chat ID",
  "watchers.github_ci": "GitHub CI",
  "watchers.email_vip": "VIP email",
  "watchers.calendar": "Calendar",
  "watchers.jobs": "Job feeds",
  "watchers.github_ci.repos": "Repositories (owner/name)",
  "watchers.email_vip.senders": "Senders",
  "watchers.calendar.lead_minutes": "Minutes before an event",
  "watchers.jobs.feeds": "Feed URLs (RSS, Atom or JSON)",
  "ingest.folders": "Folders",
  "fs.allowed_roots": "Allowed folders",
  "shell.allowlist": "Allowed programs",
};

const HELP: Record<string, string> = {
  "voice.sensitivity": "0–1. Higher wakes more easily.",
  "models.tts_voice": "The voice Santro replies in. You can also say “use a female voice”.",
  "telegram.allowed_chat_id": "Only this chat may talk to Santro. Leave empty to block everyone.",
  "fs.allowed_roots": "Paths are resolved (including symlinks) before every check.",
  "shell.allowlist": "Every shell command still needs your approval in the app.",
};

const ORDERED = new Set(["briefs.sections"]);
const DEVICES = new Set(["voice.input_device", "voice.output_device"]);
const VOICE = "models.tts_voice";
const TIME_KEYS = new Set(["quiet_hours.start", "quiet_hours.end"]);
const TIME = /^([01]\d|2[0-3]):[0-5]\d$/;

const root = settingsSchema as unknown as { properties: Record<SectionKey, JsonSchema> };

function unwrap(node: JsonSchema): { node: JsonSchema; nullable: boolean } {
  const variants = node.anyOf;
  if (!variants) return { node, nullable: false };
  const real = variants.filter((v) => v.type !== "null");
  return {
    node: { ...node, ...real[0], anyOf: undefined },
    nullable: real.length < variants.length,
  };
}

function prettify(name: string): string {
  return name.replaceAll("_", " ").replace(/^\w/, (c) => c.toUpperCase());
}

function enumOf(node: JsonSchema): readonly string[] | undefined {
  if (node.enum) return node.enum.map(String);
  if (node.const !== undefined) return [String(node.const)];
  return undefined;
}

function leaf(section: SectionKey, path: string[], raw: JsonSchema): FieldSpec {
  const id = [section, ...path].join(".");
  const { node, nullable } = unwrap(raw);
  const name = path.at(-1) ?? section;
  const base = {
    path,
    name,
    nullable,
    label: LABELS[id] ?? (name === "interval_s" ? "Check every (seconds)" : prettify(name)),
    help: HELP[id],
  };
  if (DEVICES.has(id)) return { ...base, kind: "device" };
  if (id === VOICE) return { ...base, kind: "voice" };
  if (node.type === "boolean") return { ...base, kind: "boolean" };
  if (node.type === "integer" || node.type === "number")
    return {
      ...base,
      kind: node.type === "integer" ? "integer" : "number",
      min: node.minimum,
      max: node.maximum,
    };
  if (node.type === "array") {
    const items = node.items ?? {};
    const options = enumOf(items);
    if (options) return { ...base, kind: "enum-list", options };
    return { ...base, kind: ORDERED.has(id) ? "ordered-list" : "list" };
  }
  const options = enumOf(node);
  if (options) return { ...base, kind: "enum", options };
  if (TIME_KEYS.has(id) || name.endsWith("_time")) return { ...base, kind: "time" };
  return { ...base, kind: "text" };
}

/** The section's fields, grouped by nested object (watchers → github_ci, email_vip, …). */
export function groupsFor(section: SectionKey): FieldGroup[] {
  const node = root.properties[section];
  if (!node.properties) return [{ path: [], label: "", fields: [leaf(section, [], node)] }];
  const groups: FieldGroup[] = [{ path: [], label: "", fields: [] }];
  for (const [key, child] of Object.entries(node.properties)) {
    if (child.properties) {
      groups.push({
        path: [key],
        label: LABELS[`${section}.${key}`] ?? prettify(key),
        fields: Object.entries(child.properties).map(([name, grand]) =>
          leaf(section, [key, name], grand),
        ),
      });
    } else {
      groups[0]?.fields.push(leaf(section, [key], child));
    }
  }
  return groups.filter((group) => group.fields.length);
}

function validator(field: FieldSpec): z.ZodType {
  let schema: z.ZodType;
  switch (field.kind) {
    case "boolean":
      schema = z.boolean();
      break;
    case "number":
    case "integer": {
      let number = field.kind === "integer" ? z.number().int("Whole numbers only") : z.number();
      if (field.min !== undefined) number = number.min(field.min, `At least ${field.min}`);
      if (field.max !== undefined) number = number.max(field.max, `At most ${field.max}`);
      schema = number;
      break;
    }
    case "time":
      schema = z.string().regex(TIME, "Use 24-hour HH:MM");
      break;
    case "enum":
      schema = z.enum(field.options as [string, ...string[]]);
      break;
    case "enum-list":
      schema = z.array(z.enum(field.options as [string, ...string[]]));
      break;
    case "list":
    case "ordered-list":
      schema = z.array(z.string().trim().min(1));
      break;
    default:
      schema = field.nullable ? z.string() : z.string().trim().min(1, "Required");
  }
  return field.nullable ? schema.nullable() : schema;
}

/** A zod schema for one section's form values (same shape as `Settings[section]`). */
export function sectionSchema(section: SectionKey): z.ZodType {
  const groups = groupsFor(section);
  const top = groups.find((group) => group.path.length === 0);
  if (section === "profile") {
    const field = top?.fields[0];
    if (!field) throw new Error("profile has no field");
    return z.object({ value: validator(field) });
  }
  const shape: Record<string, z.ZodType> = {};
  for (const field of top?.fields ?? []) shape[field.name] = validator(field);
  for (const group of groups.filter((g) => g.path.length)) {
    const nested: Record<string, z.ZodType> = {};
    for (const field of group.fields) nested[field.name] = validator(field);
    shape[group.path[0] as string] = z.object(nested);
  }
  return z.object(shape);
}

/** Server validation errors (`details[].loc`) → form field names. */
export function serverFieldErrors(
  section: SectionKey,
  details: unknown,
): { name: string; message: string }[] {
  if (!Array.isArray(details)) return [];
  return details.flatMap((item: unknown) => {
    if (!item || typeof item !== "object") return [];
    const { loc, msg } = item as { loc?: unknown; msg?: unknown };
    if (!Array.isArray(loc)) return [];
    const parts = loc.map(String);
    const at = parts.indexOf(section);
    if (at < 0) return [];
    const rest = parts.slice(at + 1);
    const name = section === "profile" ? "value" : rest.join(".");
    return name ? [{ name, message: String(msg ?? "Invalid value") }] : [];
  });
}
