// The mini window (tray → "Mini orb"): an always-on-top orb with live captions. It's its own
// webview, so it opens its own connection to the core (read-only: it never acts on its own).
import { useQueryClient } from "@tanstack/react-query";
import { Maximize2, X } from "lucide-react";
import { useEffect } from "react";
import { Orb } from "../features/orb/Orb";
import { useCaptions } from "../stores/captions";
import { startConnection, useConnection } from "../stores/connection";
import { useVoice } from "../stores/voice";
import { showMainWindow, toggleMiniWindow } from "./bridge";

const STATE_TEXT: Record<string, string> = {
  idle: "Say “Hey Santro”",
  listening: "Listening…",
  thinking: "Thinking…",
  speaking: "Speaking",
  muted: "Muted",
  disabled: "Voice off",
};

export function MiniApp() {
  const queryClient = useQueryClient();
  const phase = useConnection((state) => state.phase);
  const voice = useVoice((state) => state.status.state);
  const { heard, reply } = useCaptions();

  useEffect(() => startConnection(queryClient, null), [queryClient]);
  useEffect(() => {
    document.documentElement.dataset.theme =
      localStorage.getItem("santro.theme") === "light" ? "light" : "dark";
    document.body.classList.add("mini-body");
  }, []);

  return (
    <main className="mini" data-tauri-drag-region aria-label="Santro mini orb">
      <div className="mini-bar" data-tauri-drag-region>
        <button aria-label="Open Santro" onClick={() => void showMainWindow()}>
          <Maximize2 size={13} aria-hidden="true" />
        </button>
        <button aria-label="Hide the mini orb" onClick={() => void toggleMiniWindow()}>
          <X size={13} aria-hidden="true" />
        </button>
      </div>
      <div className="mini-orb" onDoubleClick={() => void showMainWindow()}>
        <Orb />
      </div>
      <p className="mini-state" role="status">
        {phase === "online" ? STATE_TEXT[voice] : "Core offline"}
      </p>
      <div className="mini-captions" aria-live="polite">
        {heard && <p className="mini-heard">“{heard}”</p>}
        {reply && <p className="mini-reply">{reply}</p>}
      </div>
    </main>
  );
}
