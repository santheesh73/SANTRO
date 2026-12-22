import { beforeEach, expect, it } from "vitest";
import type { SantroEvent } from "../../src/api/events";
import { dispatchCoreEvent } from "../../src/stores/connection";
import { useRuns } from "../../src/stores/runs";
import type { Message } from "../../src/stores/runs";
import { normalMode } from "./fixtures/modes";

const envelope = { v: 1 as const, id: "evt_01", ts: "2026-11-22T13:20:05Z", session_id: "ses_1" };

const hello: SantroEvent = {
  ...envelope,
  session_id: null,
  type: "hello",
  data: {
    contract_version: "1.0.0",
    server_version: "test-core",
    voice: { running: true, state: "idle", available: true, reason: null },
    pending_approvals: 0,
    active_mode: normalMode,
  },
};

function message(id: string, content: string, role: Message["role"] = "user"): Message {
  return {
    id,
    session_id: "ses_1",
    role,
    content,
    run_id: null,
    created_at: "2026-11-22T13:20:05Z",
    meta: {},
  };
}

function start(runId: string) {
  dispatchCoreEvent({
    ...envelope,
    type: "run.started",
    data: { run_id: runId, message_id: "msg_1", channel: "app", route: "agent" },
  });
}

beforeEach(() => {
  useRuns.setState({
    sessions: [],
    selectedSessionId: "ses_1",
    messages: [],
    loaded: true,
    runs: {},
  });
});

it("forgets a run that was in progress when the core comes back", () => {
  useRuns.getState().addMessage(message("msg_1", "slow please"));
  useRuns.getState().setSending(true);
  start("run_done");
  dispatchCoreEvent({
    ...envelope,
    type: "run.finished",
    data: { run_id: "run_done", status: "succeeded", error: null, duration_ms: 5 },
  });
  useRuns.getState().setSending(true);
  start("run_lost");

  dispatchCoreEvent(hello);

  const state = useRuns.getState();
  expect(state.sending).toBe(false);
  expect(Object.keys(state.runs)).toEqual(["run_done"]);
  // Empty, so that Chat loads the conversation again; it stays the open one.
  expect(state.messages).toEqual([]);
  expect(state.loaded).toBe(false);
  expect(state.selectedSessionId).toBe("ses_1");
});

it("keeps a message sent while the history was loading", () => {
  useRuns.getState().addMessage(message("msg_new", "sent meanwhile"));
  useRuns.getState().setMessages([message("msg_old", "from before")]);
  expect(useRuns.getState().messages.map((item) => item.id)).toEqual(["msg_old", "msg_new"]);

  // The core's copy wins over a half-streamed one.
  useRuns.setState({ messages: [message("msg_reply", "Half a", "assistant")] });
  useRuns.getState().setMessages([message("msg_reply", "Half a reply", "assistant")]);
  expect(useRuns.getState().messages.map((item) => item.content)).toEqual(["Half a reply"]);
});
