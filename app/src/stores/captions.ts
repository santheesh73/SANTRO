// Live captions for the mini orb: what you're saying (stt.partial/final) and the reply as it
// streams (assistant.token/done). Only the tail is kept: the mini window shows two lines.
import { create } from "zustand";
import type { SantroEvent } from "../api/events";

export const CAPTION_CHARS = 160;

export type Captions = { heard: string; reply: string; runId: string | null };

const empty: Captions = { heard: "", reply: "", runId: null };

function tail(text: string): string {
  // Only the start is trimmed: tokens arrive as "It's " + "9 AM.", so trailing spaces matter.
  const clean = text.replace(/\s+/g, " ").trimStart();
  return clean.length <= CAPTION_CHARS ? clean : "…" + clean.slice(-(CAPTION_CHARS - 1));
}

export function captionsReduce(state: Captions, event: SantroEvent): Captions {
  switch (event.type) {
    case "stt.partial":
    case "stt.final":
      return { heard: tail(event.data.text), reply: "", runId: null };
    case "run.started":
      return { ...state, reply: "", runId: event.data.run_id };
    case "assistant.token":
      if (state.runId && event.data.run_id !== state.runId) return state;
      return { ...state, runId: event.data.run_id, reply: tail(state.reply + event.data.delta) };
    case "assistant.done":
      if (state.runId && event.data.run_id !== state.runId) return state;
      return { ...state, reply: tail(event.data.message.content) };
    case "run.finished":
      if (event.data.run_id !== state.runId || event.data.status !== "failed") return state;
      return { ...state, reply: tail(`⚠ ${event.data.error?.message ?? "Something went wrong."}`) };
    default:
      return state;
  }
}

export const useCaptions = create<Captions>(() => empty);

export function dispatchCaption(event: SantroEvent) {
  const next = captionsReduce(useCaptions.getState(), event);
  if (next !== useCaptions.getState()) useCaptions.setState(next);
}
