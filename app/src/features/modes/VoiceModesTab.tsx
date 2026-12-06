// Settings → Voice modes: switching options, each mode's voice and effects, and auto-switch.
import { Plus, RotateCcw, Trash2, Volume2 } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { useCoreClient } from "../../api/useCoreClient";
import type { components } from "../../api/schema";
import { useMode } from "../../stores/mode";
import type { Settings } from "../settings/fields";
import type { VoiceMode } from "../../stores/mode";
import { useVoice } from "../../stores/voice";
import { editMode, loadModes, previewMode, resetMode } from "./api";
import { ModeIcon } from "./ModeIcon";

type ModeSettings = NonNullable<Settings["modes"]>;
type FullModeSettings = {
  active: string;
  confirm_on_switch: boolean;
  earcons: boolean;
  auto_switch: { enabled: boolean; rules: ModeRule[] };
};

/** The settings with every default filled in (the schema marks defaulted fields optional). */
export function fullModeSettings(value: ModeSettings | undefined): FullModeSettings {
  return {
    active: value?.active ?? "normal",
    confirm_on_switch: value?.confirm_on_switch ?? true,
    earcons: value?.earcons ?? true,
    auto_switch: {
      enabled: value?.auto_switch?.enabled ?? false,
      rules: value?.auto_switch?.rules ?? [],
    },
  };
}
type ModeRule = components["schemas"]["ModeRule"];
type Fx = components["schemas"]["ModeFx"];
type VoiceOption = components["schemas"]["VoiceOption"];
type Weekday = ModeRule["days"][number];
type Result = { ok: boolean };

const WEEKDAYS: Weekday[] = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
const TIME = /^([01]\d|2[0-3]):[0-5]\d$/;

const FX_SLIDERS: {
  key: Exclude<keyof Fx, "compressor">;
  label: string;
  min: number;
  max: number;
  step: number;
  unit: string;
}[] = [
  { key: "pitch_semitones", label: "Pitch", min: -6, max: 6, step: 0.5, unit: " st" },
  { key: "low_shelf_db", label: "Bass", min: -12, max: 12, step: 0.5, unit: " dB" },
  { key: "high_shelf_db", label: "Treble", min: -12, max: 12, step: 0.5, unit: " dB" },
  { key: "drive_db", label: "Grit", min: 0, max: 6, step: 0.5, unit: " dB" },
  { key: "reverb_mix", label: "Room", min: 0, max: 0.3, step: 0.01, unit: "" },
  { key: "gain_db", label: "Volume", min: -12, max: 12, step: 0.5, unit: " dB" },
];

function fxOf(mode: VoiceMode): Fx {
  return {
    pitch_semitones: mode.fx.pitch_semitones ?? 0,
    gain_db: mode.fx.gain_db ?? 0,
    low_shelf_db: mode.fx.low_shelf_db ?? 0,
    high_shelf_db: mode.fx.high_shelf_db ?? 0,
    compressor: mode.fx.compressor ?? false,
    reverb_mix: mode.fx.reverb_mix ?? 0,
    drive_db: mode.fx.drive_db ?? 0,
  };
}

/** Rules that the core would refuse, with why ("" when fine). */
export function ruleProblem(rule: ModeRule, modes: string[]): string {
  if (!modes.includes(rule.mode)) return "Pick a mode.";
  if (!rule.days.length) return "Pick at least one day.";
  if (!TIME.test(rule.start) || !TIME.test(rule.end)) return "Use 24-hour HH:MM.";
  if (rule.start === rule.end) return "Start and end must differ.";
  return "";
}

type Message = { ok: boolean; text: string } | null;

function ModeEditor({
  mode,
  voices,
  message,
  setMessage,
}: {
  mode: VoiceMode;
  voices: VoiceOption[];
  /** Kept by the parent: a save reloads the mode, which remounts this editor. */
  message: Message;
  setMessage: (message: Message) => void;
}) {
  const voiceRunning = useVoice((state) => state.status.running);
  const [voice, setVoice] = useState(mode.tts.voice);
  const [speed, setSpeed] = useState(mode.tts.speed);
  const [fx, setFx] = useState<Fx>(() => fxOf(mode));

  const blended = mode.tts.voice.includes("+");
  const choices = voices.some((v) => v.id === voice)
    ? voices
    : [{ id: voice, name: blended ? `Blend (${voice})` : voice } as VoiceOption, ...voices];

  async function save() {
    const patch: components["schemas"]["ModePatch"] = {
      tts: { speed, ...(voice !== mode.tts.voice ? { voice } : {}) },
      fx,
    };
    const error = await editMode(mode.id, patch);
    setMessage(error ? { ok: false, text: error } : { ok: true, text: `${mode.name} saved.` });
  }

  async function reset() {
    const error = await resetMode(mode.id);
    setMessage(error ? { ok: false, text: error } : { ok: true, text: `${mode.name} reset.` });
  }

  return (
    <section className="mode-editor" aria-label={`${mode.name} mode`}>
      <header>
        <h3>
          <ModeIcon name={mode.ui.icon} size={18} /> {mode.name}
        </h3>
        <p>{mode.tagline}</p>
      </header>
      {mode.warnings.map((warning) => (
        <p key={warning} className="mode-warning" role="note">
          {warning}
        </p>
      ))}
      <label className="mode-field">
        <span>Voice ({mode.tts.engine})</span>
        <select value={voice} onChange={(event) => setVoice(event.target.value)}>
          {choices.map((option) => (
            <option key={option.id} value={option.id}>
              {option.name}
              {option.gender ? ` — ${option.gender}` : ""}
              {option.installed === false ? " (not downloaded)" : ""}
            </option>
          ))}
        </select>
      </label>
      <label className="mode-field">
        <span>
          Speed <span aria-hidden="true">{speed.toFixed(2)}×</span>
        </span>
        <input
          type="range"
          aria-label="Speed"
          aria-valuetext={`${speed.toFixed(2)} times`}
          min={0.7}
          max={1.4}
          step={0.01}
          value={speed}
          onChange={(event) => setSpeed(Number(event.target.value))}
        />
      </label>
      {FX_SLIDERS.map(({ key, label, min, max, step, unit }) => (
        <label className="mode-field" key={key}>
          <span>
            {label}{" "}
            <span aria-hidden="true">
              {fx[key] ?? 0}
              {unit}
            </span>
          </span>
          <input
            type="range"
            aria-label={label}
            aria-valuetext={`${fx[key] ?? 0}${unit}`}
            min={min}
            max={max}
            step={step}
            value={fx[key] ?? 0}
            onChange={(event) => setFx({ ...fx, [key]: Number(event.target.value) })}
          />
        </label>
      ))}
      <label className="mode-toggle">
        <input
          type="checkbox"
          checked={fx.compressor ?? false}
          onChange={(event) => setFx({ ...fx, compressor: event.target.checked })}
        />
        Even out loud and soft words (compressor)
      </label>
      <div className="mode-actions">
        <button className="primary-button" onClick={() => void save()}>
          Save {mode.name}
        </button>
        <button
          className="secondary-button"
          disabled={!voiceRunning}
          title={voiceRunning ? undefined : "Start voice to preview"}
          onClick={() =>
            void previewMode(mode.id).then(
              (error) => error && setMessage({ ok: false, text: error }),
            )
          }
        >
          <Volume2 size={15} aria-hidden="true" /> Preview saved voice
        </button>
        {mode.builtin && mode.overridden && (
          <button className="secondary-button" onClick={() => void reset()}>
            <RotateCcw size={15} aria-hidden="true" /> Reset to preset
          </button>
        )}
      </div>
      {message && (
        <p
          role={message.ok ? "status" : "alert"}
          className={message.ok ? "settings-notice" : "chat-error"}
        >
          {message.text}
        </p>
      )}
    </section>
  );
}

export function VoiceModesTab({
  value: raw,
  online,
  onSave,
}: {
  value: ModeSettings | undefined;
  online: boolean;
  onSave: (value: FullModeSettings) => Promise<Result>;
}) {
  const [value, setValue] = useState(() => fullModeSettings(raw));
  useEffect(() => setValue(fullModeSettings(raw)), [raw]);
  // Optimistic: toggles show at once and back-to-back saves build on each other.
  function commit(next: FullModeSettings) {
    setValue(next);
    void onSave(next).then((result) => {
      if (!result.ok) setValue(fullModeSettings(raw));
    });
  }
  const client = useCoreClient();
  const { modes, active } = useMode();
  const [selected, setSelected] = useState<string | null>(null);
  const [message, setMessage] = useState<Message>(null);
  const [voices, setVoices] = useState<VoiceOption[]>([]);
  const [rules, setRules] = useState<ModeRule[]>(value.auto_switch.rules);
  const [autoOn, setAutoOn] = useState(value.auto_switch.enabled);
  const editing = modes.find((mode) => mode.id === (selected ?? active?.id)) ?? modes[0];
  const engine = editing?.tts.engine;
  const ids = useMemo(() => modes.map((mode) => mode.id), [modes]);
  const problems = rules.map((rule) => ruleProblem(rule, ids));

  useEffect(() => {
    if (online) void loadModes();
  }, [online]);

  useEffect(() => {
    if (!online || !engine) return;
    let live = true;
    void client
      .GET("/api/v1/voice/voices", { params: { query: { engine } } })
      .then(({ data }) => live && data && setVoices(data));
    return () => {
      live = false;
    };
  }, [client, engine, online]);

  return (
    <div className="voice-modes-tab">
      <fieldset className="mode-general">
        <legend>Switching</legend>
        <label className="mode-toggle">
          <input
            type="checkbox"
            checked={value.confirm_on_switch}
            disabled={!online}
            onChange={(event) => commit({ ...value, confirm_on_switch: event.target.checked })}
          />
          Say a line in the new voice when I switch from the app, tray or Telegram
        </label>
        <label className="mode-toggle">
          <input
            type="checkbox"
            checked={value.earcons}
            disabled={!online}
            onChange={(event) => commit({ ...value, earcons: event.target.checked })}
          />
          Play a short sound first
        </label>
      </fieldset>

      <div role="tablist" aria-label="Mode to edit" className="mode-chips">
        {modes.map((mode) => (
          <button
            key={mode.id}
            role="tab"
            aria-selected={mode.id === editing?.id}
            className="mode-tab"
            onClick={() => {
              setSelected(mode.id);
              setMessage(null);
            }}
          >
            <ModeIcon name={mode.ui.icon} size={15} /> {mode.name}
            {mode.id === active?.id && <span className="mode-active-dot"> (active)</span>}
          </button>
        ))}
      </div>
      {editing ? (
        <ModeEditor
          key={`${editing.id}:${JSON.stringify(editing)}`}
          mode={editing}
          voices={voices}
          message={message}
          setMessage={setMessage}
        />
      ) : (
        <p className="session-empty">{online ? "Loading modes…" : "Connect to the core."}</p>
      )}

      <fieldset className="mode-rules">
        <legend>Auto-switch</legend>
        <p className="mode-hint">
          Switch at these times (your time zone). A switch you make yourself holds until the next
          start or end; outside every rule Santro goes back to Normal.
        </p>
        <label className="mode-toggle">
          <input
            type="checkbox"
            checked={autoOn}
            onChange={(event) => setAutoOn(event.target.checked)}
          />
          Auto-switch on
        </label>
        {rules.map((rule, index) => (
          <div className="mode-rule" key={index} role="group" aria-label={`Rule ${index + 1}`}>
            <select
              aria-label="Mode"
              value={rule.mode}
              onChange={(event) =>
                setRules(
                  rules.map((r, i) => (i === index ? { ...r, mode: event.target.value } : r)),
                )
              }
            >
              {modes.map((mode) => (
                <option key={mode.id} value={mode.id}>
                  {mode.name}
                </option>
              ))}
            </select>
            <span className="mode-days">
              {WEEKDAYS.map((day) => (
                <label key={day}>
                  <input
                    type="checkbox"
                    checked={rule.days.includes(day)}
                    onChange={(event) =>
                      setRules(
                        rules.map((r, i) =>
                          i === index
                            ? {
                                ...r,
                                days: event.target.checked
                                  ? WEEKDAYS.filter((d) => d === day || r.days.includes(d))
                                  : r.days.filter((d) => d !== day),
                              }
                            : r,
                        ),
                      )
                    }
                  />
                  {day}
                </label>
              ))}
            </span>
            <input
              type="time"
              aria-label="From"
              value={rule.start}
              onChange={(event) =>
                setRules(
                  rules.map((r, i) => (i === index ? { ...r, start: event.target.value } : r)),
                )
              }
            />
            <input
              type="time"
              aria-label="Until"
              value={rule.end}
              onChange={(event) =>
                setRules(rules.map((r, i) => (i === index ? { ...r, end: event.target.value } : r)))
              }
            />
            <button
              className="icon-button"
              aria-label={`Remove rule ${index + 1}`}
              onClick={() => setRules(rules.filter((_r, i) => i !== index))}
            >
              <Trash2 size={15} aria-hidden="true" />
            </button>
            {problems[index] && <span className="setting-error">{problems[index]}</span>}
          </div>
        ))}
        <div className="mode-actions">
          <button
            className="secondary-button"
            onClick={() =>
              setRules([
                ...rules,
                {
                  mode: "work",
                  days: ["mon", "tue", "wed", "thu", "fri"],
                  start: "09:00",
                  end: "18:00",
                },
              ])
            }
          >
            <Plus size={15} aria-hidden="true" /> Add rule
          </button>
          <button
            className="primary-button"
            disabled={!online || problems.some(Boolean)}
            onClick={() => commit({ ...value, auto_switch: { enabled: autoOn, rules } })}
          >
            Save auto-switch
          </button>
        </div>
      </fieldset>
    </div>
  );
}
