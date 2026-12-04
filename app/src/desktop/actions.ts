// What the tray, global shortcuts and in-window keys do. They call the core like the rest of
// the UI (REST with the connection's token).
import { createCoreClient } from "../api/client";
import { coreToken } from "../stores/connection";
import { useVoice } from "../stores/voice";

const core = () => createCoreClient(coreToken);
let talking = false;

export async function pttStart(): Promise<void> {
  if (talking) return;
  talking = true;
  await core().POST("/api/v1/voice/ptt/start");
}

export async function pttStop(): Promise<void> {
  if (!talking) return;
  talking = false;
  await core().POST("/api/v1/voice/ptt/stop");
}

/** The tray has no "hold": one click starts listening, the next one stops. */
export async function pttToggle(): Promise<void> {
  await (talking ? pttStop() : pttStart());
}

export async function toggleMute(): Promise<void> {
  const muted = useVoice.getState().status.state === "muted";
  const { data } = await core().POST(muted ? "/api/v1/voice/unmute" : "/api/v1/voice/mute");
  if (data) useVoice.setState({ status: data });
}

export async function runMorningBrief(): Promise<void> {
  await core().POST("/api/v1/briefs/{kind}/run", { params: { path: { kind: "morning" } } });
}

export async function killEverything(): Promise<string> {
  const { data, error } = await core().POST("/api/v1/kill");
  if (error) return error.error.message;
  return `Stopped ${data.cancelled_runs} runs and ${data.cancelled_actions} actions${data.voice_stopped ? "; voice stopped" : ""}.`;
}
