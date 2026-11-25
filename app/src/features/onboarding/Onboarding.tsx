import { useMemo, useState } from "react";
import type { FormEvent } from "react";
import { createCoreClient } from "../../api/client";
import type { Health } from "../../api/client";
import type { components } from "../../api/schema";
import { Orb } from "../orb/Orb";
import { useVoice } from "../../stores/voice";

export function Onboarding({
  token,
  health,
  onComplete,
}: {
  token: string | null;
  health: Health | null;
  onComplete: () => void;
}) {
  const client = useMemo(() => createCoreClient(() => token), [token]);
  const voice = useVoice((state) => state.status);
  const [name, setName] = useState("Santheesh");
  const [city, setCity] = useState("");
  const [timezone, setTimezone] = useState(
    Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
  );
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);

  async function saveProfile(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    const { error } = await client.PATCH("/api/v1/settings", {
      body: {
        user: { name: name.trim(), city: city.trim() || null, timezone },
      } as components["schemas"]["SettingsPatch"],
    });
    setBusy(false);
    setStatus(error ? error.error.message : "Profile saved.");
  }
  async function microphoneTest() {
    setBusy(true);
    setStatus("Speak a short phrase to test push-to-talk.");
    const start = await client.POST("/api/v1/voice/ptt/start");
    if (start.error) {
      setBusy(false);
      setStatus(start.error.error.message);
      return;
    }
    window.setTimeout(async () => {
      const stop = await client.POST("/api/v1/voice/ptt/stop");
      setBusy(false);
      setStatus(stop.error ? stop.error.error.message : "Microphone test complete.");
    }, 2500);
  }
  return (
    <div className="onboarding-scrim">
      <section
        className="onboarding-card"
        role="dialog"
        aria-modal="true"
        aria-labelledby="onboarding-title"
      >
        <p className="eyebrow">FIRST RUN</p>
        <h1 id="onboarding-title">Set up Santro</h1>
        <p>Your Core is connected. Review the detected profile, add your details, and try voice.</p>
        <div className="onboarding-profile">
          <span>Core status</span>
          <b>{health?.status ?? "Connecting"}</b>
          <span>Recommended profile</span>
          <b>{health?.profile ?? "—"}</b>
          <span>Models loaded</span>
          <b>
            {health?.models_loaded.length ? health.models_loaded.join(", ") : "Waiting for Core"}
          </b>
        </div>
        <form onSubmit={(event) => void saveProfile(event)} className="onboarding-form">
          <label>
            Name
            <input value={name} onChange={(event) => setName(event.target.value)} required />
          </label>
          <label>
            City
            <input
              value={city}
              onChange={(event) => setCity(event.target.value)}
              placeholder="Optional"
            />
          </label>
          <label>
            Timezone
            <input
              value={timezone}
              onChange={(event) => setTimezone(event.target.value)}
              required
            />
          </label>
          <button className="primary-button" disabled={busy}>
            Save profile
          </button>
        </form>
        <div className="onboarding-voice">
          <Orb />
          <div>
            <b>Microphone check</b>
            <p>
              Hold-to-talk runs a short microphone check. Then say “Hey Santro” to try the wake
              phrase.
            </p>
            <small>Voice: {voice.state}</small>
            <button
              className="secondary-button"
              onClick={() => void microphoneTest()}
              disabled={busy}
            >
              Test microphone
            </button>
          </div>
        </div>
        {status && <p role="status">{status}</p>}
        <button className="primary-button onboarding-done" onClick={onComplete}>
          Continue to Santro
        </button>
      </section>
    </div>
  );
}
