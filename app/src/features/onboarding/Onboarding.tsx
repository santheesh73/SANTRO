import { Check, Cpu, Mic, Radio, UserRound } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent, KeyboardEvent } from "react";
import type { Health } from "../../api/client";
import type { components } from "../../api/schema";
import { useCoreClient } from "../../api/useCoreClient";
import { useVoice } from "../../stores/voice";
import { Orb } from "../orb/Orb";
import {
  HEARD_LEVEL,
  WAKE_TIMEOUT_S,
  hardwareSummary,
  isTimezone,
  loadBenchmark,
  localTime,
  profileAdvice,
  timezones,
} from "./setup";
import type { BenchmarkState, Profile } from "./setup";

type Settings = components["schemas"]["Settings"];
type Step = "pc" | "you" | "voice" | "done";
type TestResult = "untested" | "passed" | "failed" | "skipped";

const STEPS: { id: Step; label: string; icon: typeof Cpu }[] = [
  { id: "pc", label: "Your PC", icon: Cpu },
  { id: "you", label: "About you", icon: UserRound },
  { id: "voice", label: "Voice", icon: Mic },
  { id: "done", label: "Done", icon: Check },
];

const ZONES = timezones();

// ----------------------------------------------------------------------------- step 1

function PcStep({
  health,
  active,
  benchmark,
  onUseProfile,
  busy,
}: {
  health: Health | null;
  active: Profile | undefined;
  benchmark: BenchmarkState;
  onUseProfile: (profile: Profile) => void;
  busy: boolean;
}) {
  const recommended = benchmark.kind === "ok" ? benchmark.benchmark.recommended_profile : undefined;
  const advice = profileAdvice(active, recommended);
  return (
    <>
      <dl className="onboarding-profile" aria-label="This PC">
        <dt>Core</dt>
        <dd>{health ? `${health.status} · v${health.version}` : "Connecting…"}</dd>
        <dt>Active profile</dt>
        <dd>{active ?? "—"}</dd>
        <dt>Models loaded</dt>
        <dd>
          {health?.models_loaded.length
            ? health.models_loaded.join(", ")
            : "None yet. Is Ollama running? Setup pulls the models for your profile."}
        </dd>
        {benchmark.kind === "ok" && (
          <>
            <dt>Hardware</dt>
            <dd>{hardwareSummary(benchmark.benchmark)}</dd>
            <dt>Ollama speed</dt>
            <dd>
              {benchmark.benchmark.ollama_tokens_per_s == null
                ? "Not measured"
                : `${benchmark.benchmark.ollama_tokens_per_s} tokens/s`}
            </dd>
            <dt>Recommended profile</dt>
            <dd>{benchmark.benchmark.recommended_profile}</dd>
          </>
        )}
      </dl>
      {benchmark.kind === "loading" && (
        <p className="onboarding-muted">Reading the hardware benchmark…</p>
      )}
      {benchmark.kind === "missing" && (
        <p className="onboarding-note">
          No hardware benchmark yet. Run <code>scripts/setup.sh</code> (or{" "}
          <code>scripts\setup.ps1</code> on Windows) to measure this PC and pick a profile.
        </p>
      )}
      {benchmark.kind === "browser" && (
        <p className="onboarding-note">
          The hardware benchmark is shown in the desktop app. Here you see the profile the Core
          reports.
        </p>
      )}
      {benchmark.kind === "error" && <p className="onboarding-note">{benchmark.message}</p>}
      {advice && (
        <p className={`onboarding-advice ${advice.tone}`} role="status">
          {advice.text}
          {advice.tone === "info" && recommended && (
            <button
              type="button"
              className="secondary-button"
              disabled={busy}
              onClick={() => onUseProfile(recommended)}
            >
              Use {recommended}
            </button>
          )}
        </p>
      )}
    </>
  );
}

// ----------------------------------------------------------------------------- step 2

function YouStep({ settings, onSaved }: { settings: Settings | null; onSaved: () => void }) {
  const client = useCoreClient();
  const [name, setName] = useState("");
  const [city, setCity] = useState("");
  const [timezone, setTimezone] = useState(
    Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC",
  );
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const loaded = useRef(false);

  useEffect(() => {
    if (!settings || loaded.current) return;
    loaded.current = true;
    const user = settings.user;
    if (!user) return;
    setName(user.name);
    setCity(user.city ?? "");
    if (user.timezone) setTimezone(user.timezone);
  }, [settings]);

  const zoneOk = isTimezone(timezone);
  async function save(event: FormEvent) {
    event.preventDefault();
    if (!name.trim()) return setError("Tell Santro what to call you.");
    if (!zoneOk) return setError("Pick a time zone from the list, e.g. Asia/Kolkata.");
    setBusy(true);
    setError("");
    const { error: failed } = await client.PATCH("/api/v1/settings", {
      body: { user: { name: name.trim(), city: city.trim() || null, timezone: timezone.trim() } },
    });
    setBusy(false);
    if (failed) setError(failed.error.message);
    else onSaved();
  }

  return (
    <form className="onboarding-form" onSubmit={(event) => void save(event)} noValidate>
      <label>
        What should Santro call you?
        <input value={name} onChange={(event) => setName(event.target.value)} autoFocus />
      </label>
      <label>
        City <small>(for weather in your brief; optional)</small>
        <input
          value={city}
          onChange={(event) => setCity(event.target.value)}
          placeholder="e.g. Chennai"
        />
      </label>
      <label>
        Time zone
        <input
          value={timezone}
          onChange={(event) => setTimezone(event.target.value)}
          list="onboarding-zones"
          aria-invalid={!zoneOk}
          spellCheck={false}
        />
        <datalist id="onboarding-zones">
          {ZONES.map((zone) => (
            <option key={zone} value={zone} />
          ))}
        </datalist>
        <small>
          {zoneOk ? `It's ${localTime(timezone)} there now.` : "Not a known time zone."}
        </small>
      </label>
      {error && (
        <p className="chat-error" role="alert">
          {error}
        </p>
      )}
      <div className="onboarding-actions">
        <button className="primary-button" disabled={busy}>
          {busy ? "Saving…" : "Save and continue"}
        </button>
      </div>
    </form>
  );
}

// ----------------------------------------------------------------------------- step 3

function VoiceStep({
  settings,
  mic,
  wake,
  setMic,
  setWake,
}: {
  settings: Settings | null;
  mic: TestResult;
  wake: TestResult;
  setMic: (check: TestResult) => void;
  setWake: (check: TestResult) => void;
}) {
  const client = useCoreClient();
  const status = useVoice((state) => state.status);
  const level = useVoice((state) => state.level);
  const [message, setMessage] = useState("");
  const [holding, setHolding] = useState(false);
  const [listeningFor, setListeningFor] = useState(0); // seconds left in the wake test
  const peak = useRef(0);
  const holdingRef = useRef(false);

  // Track the loudest microphone level while the button is held.
  useEffect(() => {
    if (holding && status.state === "listening") peak.current = Math.max(peak.current, level);
  }, [holding, level, status.state]);

  // Wake test: passes when the Core starts listening without the button being held.
  useEffect(() => {
    if (listeningFor <= 0) return;
    if (status.state === "listening" && !holdingRef.current) {
      setListeningFor(0);
      setWake("passed");
      setMessage("Heard “Hey Santro”. You can ask it something now.");
      return;
    }
    const timer = window.setTimeout(() => {
      if (listeningFor === 1) {
        setWake("failed");
        setMessage(
          "I didn't hear the wake word. Try again closer to the mic, or raise the sensitivity in Settings → Voice.",
        );
      }
      setListeningFor((left) => left - 1);
    }, 1000);
    return () => window.clearTimeout(timer);
  }, [listeningFor, status.state, setWake]);

  const startVoice = useCallback(async () => {
    const { data, error } = await client.POST("/api/v1/voice/start");
    if (data) useVoice.setState({ status: data });
    setMessage(error ? error.error.message : "");
  }, [client]);

  // A press resolves to whether push-to-talk really started; release waits for it, so a quick
  // tap can't stop listening before it began (or report "heard nothing" over the real error).
  const pressing = useRef<Promise<boolean> | null>(null);

  function press() {
    if (pressing.current) return;
    holdingRef.current = true;
    peak.current = 0;
    setHolding(true);
    setMessage("Listening… say something like “what time is it”, then let go.");
    pressing.current = client
      .POST("/api/v1/voice/ptt/start")
      .then(({ error }) => error?.error.message ?? null)
      .catch(() => "Couldn't reach Santro Core. Is it still running?")
      .then((problem) => {
        if (problem == null) return true;
        holdingRef.current = false;
        setHolding(false);
        setMic("failed");
        setMessage(problem);
        return false;
      });
  }

  async function release() {
    const started = pressing.current;
    if (!started) return;
    const ok = await started;
    pressing.current = null;
    if (!ok) return;
    holdingRef.current = false;
    setHolding(false);
    await client.POST("/api/v1/voice/ptt/stop").catch(() => undefined);
    if (peak.current >= HEARD_LEVEL) {
      setMic("passed");
      setMessage("Your microphone works. Santro will answer what you said.");
    } else {
      setMic("failed");
      setMessage(
        "I didn't hear anything. Check the microphone in Settings → Voice, then try again.",
      );
    }
  }

  function key(event: KeyboardEvent<HTMLButtonElement>, down: boolean) {
    if (event.key !== " " && event.key !== "Enter") return;
    event.preventDefault();
    if (event.repeat) return;
    if (down) press();
    else void release();
  }

  if (!status.available) {
    return (
      <div className="onboarding-voice">
        <Orb />
        <div>
          <b>Voice isn't available on this PC yet</b>
          <p>{status.reason ?? "The voice process isn't installed."}</p>
          <p className="onboarding-muted">
            Run setup again with voice (<code>scripts/setup.sh --voice</code>), then reopen this
            from Settings. You can still type to Santro.
          </p>
        </div>
      </div>
    );
  }
  const muted = status.state === "muted";
  // voice.state events don't carry `running`; "disabled" means the voice process is off.
  const on = status.running && status.state !== "disabled";
  const wakeOff = settings?.voice?.ptt_only === true;
  return (
    <>
      <div className="onboarding-voice">
        <Orb />
        <div>
          <p className="onboarding-muted">Voice: {on ? status.state : "off"}</p>
          {!on && (
            <button className="secondary-button" onClick={() => void startVoice()}>
              Turn on voice
            </button>
          )}
          {muted && (
            <button
              className="secondary-button"
              onClick={() => void client.POST("/api/v1/voice/unmute")}
            >
              Unmute
            </button>
          )}
          <div
            className="meter"
            aria-label="Microphone level"
            role="meter"
            aria-valuemin={0}
            aria-valuemax={1}
            aria-valuenow={Number(level.toFixed(2))}
          >
            <span style={{ width: `${Math.min(level * 100, 100)}%` }} />
          </div>
        </div>
      </div>
      <ol className="onboarding-checks">
        <li data-result={mic}>
          <div>
            <b>1. Microphone</b>
            <p>Hold the button (or Space) and speak, then let go.</p>
          </div>
          <button
            className="primary-button"
            disabled={!on || muted}
            aria-pressed={holding}
            onPointerDown={press}
            onPointerUp={() => void release()}
            onPointerLeave={() => void release()}
            onKeyDown={(event) => key(event, true)}
            onKeyUp={(event) => key(event, false)}
          >
            <Mic aria-hidden="true" size={16} /> {holding ? "Listening…" : "Hold to talk"}
          </button>
        </li>
        <li data-result={wake}>
          <div>
            <b>2. Wake word</b>
            <p>
              {wakeOff
                ? "Push-to-talk only is on in Settings → Voice, so the wake word is off."
                : "Press Start, then say “Hey Santro”."}
            </p>
          </div>
          <button
            className="secondary-button"
            disabled={!on || muted || wakeOff || listeningFor > 0}
            onClick={() => {
              setWake("untested");
              setMessage("Say “Hey Santro”…");
              setListeningFor(WAKE_TIMEOUT_S);
            }}
          >
            <Radio aria-hidden="true" size={16} />{" "}
            {listeningFor > 0 ? `Listening (${listeningFor}s)` : "Start"}
          </button>
        </li>
      </ol>
      {message && (
        <p className="onboarding-note" role="status">
          {message}
        </p>
      )}
    </>
  );
}

// ----------------------------------------------------------------------------- wizard

const RESULT_TEXT: Record<TestResult, string> = {
  untested: "not tried",
  passed: "works",
  failed: "needs a look",
  skipped: "skipped",
};

export function Onboarding({
  health,
  onComplete,
}: {
  health: Health | null;
  onComplete: () => void;
}) {
  const client = useCoreClient();
  const [step, setStep] = useState<Step>("pc");
  const [benchmark, setBenchmark] = useState<BenchmarkState>({ kind: "loading" });
  const [settings, setSettings] = useState<Settings | null>(null);
  const [profileBusy, setProfileBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [saved, setSaved] = useState(false);
  const [mic, setMic] = useState<TestResult>("untested");
  const [wake, setWake] = useState<TestResult>("untested");

  useEffect(() => {
    void loadBenchmark().then(setBenchmark);
  }, []);

  useEffect(() => {
    void client.GET("/api/v1/settings").then(({ data }) => data && setSettings(data));
  }, [client]);

  async function applyProfile(profile: Profile) {
    setProfileBusy(true);
    const { data, error } = await client.PATCH("/api/v1/settings", { body: { profile } });
    setProfileBusy(false);
    if (error) setProblem(error.error.message);
    else {
      setProblem("");
      setSettings(data);
    }
  }

  const index = STEPS.findIndex((item) => item.id === step);
  const next = () => setStep(STEPS[index + 1]?.id ?? "done");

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
        <ol className="onboarding-steps" aria-label="Setup steps">
          {STEPS.map(({ id, label, icon: Icon }, position) => (
            <li
              key={id}
              aria-current={id === step ? "step" : undefined}
              data-state={position < index ? "done" : id === step ? "current" : "todo"}
            >
              <Icon aria-hidden="true" size={15} /> {label}
            </li>
          ))}
        </ol>

        {step === "pc" && (
          <>
            <h2>Your PC</h2>
            <PcStep
              health={health}
              active={settings?.profile ?? health?.profile}
              benchmark={benchmark}
              busy={profileBusy}
              onUseProfile={(profile) => void applyProfile(profile)}
            />
            {problem && <p className="chat-error">{problem}</p>}
            <div className="onboarding-actions">
              <button className="primary-button" onClick={next}>
                Next
              </button>
            </div>
          </>
        )}

        {step === "you" && (
          <>
            <h2>About you</h2>
            <YouStep
              settings={settings}
              onSaved={() => {
                setSaved(true);
                next();
              }}
            />
          </>
        )}

        {step === "voice" && (
          <>
            <h2>Voice</h2>
            <VoiceStep
              settings={settings}
              mic={mic}
              wake={wake}
              setMic={setMic}
              setWake={setWake}
            />
            <div className="onboarding-actions">
              <button
                className="secondary-button"
                onClick={() => {
                  if (mic === "untested") setMic("skipped");
                  if (wake === "untested") setWake("skipped");
                  next();
                }}
              >
                Skip for now
              </button>
              <button className="primary-button" onClick={next}>
                Next
              </button>
            </div>
          </>
        )}

        {step === "done" && (
          <>
            <h2>You're set</h2>
            <ul className="onboarding-summary" aria-label="Setup summary">
              <li>Profile: {settings?.profile ?? health?.profile ?? "—"}</li>
              <li>Your details: {saved ? "saved" : "not saved"}</li>
              <li>Microphone: {RESULT_TEXT[mic]}</li>
              <li>Wake word: {RESULT_TEXT[wake]}</li>
            </ul>
            <p className="onboarding-muted">
              Hold Ctrl+Alt+Space (⌘+⌥+Space on a Mac) to talk any time. You can run this setup
              again from Settings.
            </p>
            <div className="onboarding-actions">
              <button className="primary-button" onClick={onComplete}>
                Start using Santro
              </button>
            </div>
          </>
        )}

        {step !== "done" && (
          <button className="link-button onboarding-skip" onClick={onComplete}>
            Skip setup
          </button>
        )}
      </section>
    </div>
  );
}
