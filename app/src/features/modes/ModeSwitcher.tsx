// Home: one chip per voice mode (a radio group), each with a preview button.
import { Volume2 } from "lucide-react";
import { useEffect, useState } from "react";
import { useConnection } from "../../stores/connection";
import { useMode } from "../../stores/mode";
import { useVoice } from "../../stores/voice";
import { loadModes, previewMode, switchMode } from "./api";
import { ModeIcon } from "./ModeIcon";

export function ModeSwitcher() {
  const online = useConnection((state) => state.phase === "online");
  const voiceRunning = useVoice((state) => state.status.running);
  const { active, modes } = useMode();
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState<string | null>(null);

  useEffect(() => {
    if (online) void loadModes();
  }, [online]);

  if (!online || !modes.length) return null;

  async function choose(id: string) {
    if (id === active?.id) return;
    setBusy(id);
    setProblem((await switchMode(id)) ?? "");
    setBusy(null);
  }

  return (
    <section className="mode-switcher" aria-labelledby="mode-switcher-title">
      <div className="mode-switcher-head">
        <h2 id="mode-switcher-title">Voice mode</h2>
        {active && <p>{active.tagline}</p>}
      </div>
      <div role="radiogroup" aria-labelledby="mode-switcher-title" className="mode-chips">
        {modes.map((mode) => {
          const checked = mode.id === active?.id;
          return (
            <div key={mode.id} className="mode-chip" data-active={checked}>
              <button
                role="radio"
                aria-checked={checked}
                className="mode-chip-main"
                disabled={!mode.available || busy !== null}
                title={mode.available ? mode.tagline : mode.warnings.join(" ")}
                onClick={() => void choose(mode.id)}
                style={{ ["--chip-accent" as string]: mode.ui.accent }}
              >
                <ModeIcon name={mode.ui.icon} size={16} />
                {mode.name}
              </button>
              <button
                className="mode-chip-preview"
                aria-label={`Preview ${mode.name} mode`}
                title={voiceRunning ? `Hear ${mode.name}` : "Start voice to preview"}
                disabled={!voiceRunning || !mode.available}
                onClick={() => void previewMode(mode.id).then((error) => setProblem(error ?? ""))}
              >
                <Volume2 size={15} aria-hidden="true" />
              </button>
            </div>
          );
        })}
      </div>
      {active?.warnings.map((warning) => (
        <p key={warning} className="mode-warning" role="note">
          {warning}
        </p>
      ))}
      {problem && (
        <p role="alert" className="chat-error">
          {problem}
        </p>
      )}
    </section>
  );
}
