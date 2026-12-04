import { describe, expect, it } from "vitest";
import type { SantroEvent } from "../../src/api/events";
import { CAPTION_CHARS, captionsReduce } from "../../src/stores/captions";

const at = { v: 1, id: "evt_1", ts: "2026-11-29T00:00:00Z", session_id: null } as const;
const event = (type: string, data: object) => ({ ...at, type, data }) as unknown as SantroEvent;

describe("mini window captions", () => {
  it("shows what you said, then the reply as it streams", () => {
    let state = { heard: "", reply: "", runId: null as string | null };
    state = captionsReduce(state, event("stt.partial", { utterance_id: "u", text: "what time" }));
    expect(state.heard).toBe("what time");
    state = captionsReduce(
      state,
      event("run.started", { run_id: "r1", message_id: "m", route: "fast", channel: "voice" }),
    );
    state = captionsReduce(
      state,
      event("assistant.token", { run_id: "r1", message_id: "m", delta: "It's " }),
    );
    state = captionsReduce(
      state,
      event("assistant.token", { run_id: "r2", message_id: "m", delta: "other" }),
    );
    state = captionsReduce(
      state,
      event("assistant.token", { run_id: "r1", message_id: "m", delta: "9 AM." }),
    );
    expect(state).toMatchObject({ heard: "what time", reply: "It's 9 AM.", runId: "r1" });
  });

  it("says why a run failed instead of showing nothing", () => {
    const running = { heard: "hi", reply: "", runId: "r1" };
    const failed = captionsReduce(
      running,
      event("run.finished", {
        run_id: "r1",
        status: "failed",
        duration_ms: 5,
        error: { code: "unavailable", message: "Ollama isn't running" },
      }),
    );
    expect(failed.reply).toBe("⚠ Ollama isn't running");
    const other = event("run.finished", {
      run_id: "r9",
      status: "failed",
      duration_ms: 1,
      error: null,
    });
    expect(captionsReduce(running, other)).toBe(running);
  });

  it("keeps only the tail of long text", () => {
    const long = "word ".repeat(100);
    const state = captionsReduce(
      { heard: "", reply: "", runId: null },
      event("stt.final", { utterance_id: "u", text: long, message_id: "m" }),
    );
    expect(state.heard.length).toBeLessThanOrEqual(CAPTION_CHARS);
    expect(state.heard.startsWith("…")).toBe(true);
  });
});
