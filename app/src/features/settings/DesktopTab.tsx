// Settings → Desktop: global hotkeys (press the keys to record), autostart and desktop alerts.
// Stored with the Tauri store in the app (localStorage in a browser); not part of the core's
// settings, since they belong to this PC's app, not to Santro.
import { useEffect, useState } from "react";
import type { KeyboardEvent } from "react";
import { autostartEnabled, desktop, requestNativeAlerts, setAutostart } from "../../desktop/bridge";
import { usePrefs } from "../../desktop/prefs";
import {
  BINDING_LABELS,
  DEFAULT_BINDINGS,
  acceleratorFromEvent,
  formatAccelerator,
  validateBindings,
} from "../hotkeys/mapHotkey";
import type { BindableAction, HotkeyBindings } from "../hotkeys/mapHotkey";

const mac = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);

export function DesktopTab() {
  const saved = usePrefs((state) => state.bindings);
  const refused = usePrefs((state) => state.refused);
  const nativeAlerts = usePrefs((state) => state.nativeAlerts);
  const [draft, setDraft] = useState<HotkeyBindings>(saved);
  const [recording, setRecording] = useState<BindableAction | null>(null);
  const [autostart, setAutostartState] = useState<boolean | null>(null);
  const [message, setMessage] = useState("");

  useEffect(() => setDraft(saved), [saved]);
  useEffect(() => {
    void autostartEnabled()
      .then(setAutostartState)
      .catch(() => setAutostartState(null));
  }, []);

  const problems = validateBindings(draft);
  const dirty = JSON.stringify(draft) !== JSON.stringify(saved);

  function record(action: BindableAction, event: KeyboardEvent<HTMLButtonElement>) {
    if (recording !== action) return;
    event.preventDefault();
    event.stopPropagation();
    if (event.key === "Escape") return setRecording(null);
    const accelerator = acceleratorFromEvent(event);
    if (accelerator) {
      setDraft((current) => ({ ...current, [action]: accelerator }));
      setRecording(null);
    }
  }

  async function save() {
    if (Object.keys(problems).length) return;
    await usePrefs.getState().saveBindings(draft);
    setMessage("Hotkeys saved.");
  }

  async function toggleAlerts() {
    if (nativeAlerts) return usePrefs.getState().setNativeAlerts(false);
    if (await requestNativeAlerts()) await usePrefs.getState().setNativeAlerts(true);
    else setMessage("Desktop notifications aren't allowed by your system settings.");
  }

  async function toggleAutostart() {
    if (autostart == null) return;
    try {
      await setAutostart(!autostart);
      setAutostartState(!autostart);
    } catch (error) {
      setMessage(error instanceof Error ? error.message : String(error));
    }
  }

  return (
    <div className="desktop-settings">
      <fieldset className="setting-group">
        <legend>Global hotkeys</legend>
        <p className="setting-help">
          {desktop()
            ? "They work anywhere, even when Santro is hidden. Click a shortcut, then press the new keys (Esc cancels)."
            : "In the desktop app these work anywhere; here they work while this tab is focused."}
        </p>
        {(Object.keys(BINDING_LABELS) as BindableAction[]).map((action) => {
          const value = draft[action];
          const taken = refused.includes(saved[action]);
          return (
            <div className="hotkey-row" key={action}>
              <span id={`hotkey-${action}`}>{BINDING_LABELS[action]}</span>
              <button
                type="button"
                className="hotkey-key"
                id={`hotkey-${action}-key`}
                aria-labelledby={`hotkey-${action} hotkey-${action}-key`}
                aria-describedby={problems[action] || taken ? `hotkey-${action}-error` : undefined}
                aria-pressed={recording === action}
                onClick={() => setRecording(recording === action ? null : action)}
                onKeyDown={(event) => record(action, event)}
                onBlur={() => setRecording((current) => (current === action ? null : current))}
              >
                {recording === action ? "Press keys…" : formatAccelerator(value, mac)}
              </button>
              {(problems[action] || taken) && (
                <small id={`hotkey-${action}-error`} className="setting-error" role="alert">
                  {problems[action] ?? "Another app already uses this shortcut. Pick another."}
                </small>
              )}
            </div>
          );
        })}
        <div className="settings-actions">
          <button
            type="button"
            className="secondary-button"
            onClick={() => setDraft(DEFAULT_BINDINGS)}
          >
            Reset to defaults
          </button>
          <button
            type="button"
            className="primary-button"
            disabled={!dirty || Object.keys(problems).length > 0}
            onClick={() => void save()}
          >
            Save hotkeys
          </button>
        </div>
      </fieldset>

      <fieldset className="setting-group">
        <legend>App</legend>
        <label className="setting-toggle">
          <input type="checkbox" checked={nativeAlerts} onChange={() => void toggleAlerts()} />
          Desktop notifications
          <small className="setting-help">
            High priority always pops up; normal ones only when Santro isn't in front.
          </small>
        </label>
        <label className="setting-toggle">
          <input
            type="checkbox"
            checked={autostart === true}
            disabled={autostart == null}
            onChange={() => void toggleAutostart()}
          />
          Start Santro when I log in
          <small className="setting-help">
            {autostart == null ? "Available in the desktop app." : "Off unless you turn it on."}
          </small>
        </label>
      </fieldset>
      {message && (
        <p role="status" className="settings-notice">
          {message}
        </p>
      )}
    </div>
  );
}
