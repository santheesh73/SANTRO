import { create } from "zustand";
import type { components } from "../api/schema";
import type { SantroEvent } from "../api/events";

export type Session = components["schemas"]["Session"];
export type Message = components["schemas"]["Message"];
type Route = NonNullable<components["schemas"]["MessageMeta"]["route"]>;
export type RunStep = { id: string; kind: string; text: string; at: string };
export type LiveRun = {
  id: string;
  sessionId: string;
  messageId: string;
  route: Route;
  status: "running" | "succeeded" | "failed" | "cancelled";
  steps: RunStep[];
  error: string | null;
};

type ChatState = {
  sessions: Session[];
  selectedSessionId: string | null;
  messages: Message[];
  /** The history of the selected conversation has been loaded (on this connection). */
  loaded: boolean;
  runs: Record<string, LiveRun>;
  sending: boolean;
  setSessions: (sessions: Session[]) => void;
  selectSession: (id: string) => void;
  /** Show the loaded history, keeping messages that arrived while it was loading. */
  setMessages: (messages: Message[]) => void;
  addMessage: (message: Message) => void;
  setSending: (sending: boolean) => void;
  /** A new connection to the core: the events of runs in progress were missed or never come. */
  reconnected: () => void;
  dispatch: (event: SantroEvent) => void;
};

export const useRuns = create<ChatState>((set) => ({
  sessions: [],
  selectedSessionId: null,
  messages: [],
  loaded: false,
  runs: {},
  sending: false,
  setSessions: (sessions) => set({ sessions }),
  selectSession: (id) =>
    set({ selectedSessionId: id, messages: [], loaded: false, sending: false }),
  setMessages: (messages) =>
    set((state) => ({
      loaded: true,
      messages: [
        ...messages,
        ...state.messages.filter((live) => !messages.some((item) => item.id === live.id)),
      ],
    })),
  addMessage: (message) =>
    set((state) => ({
      messages: state.messages.some((item) => item.id === message.id)
        ? state.messages.map((item) => (item.id === message.id ? message : item))
        : [...state.messages, message],
    })),
  setSending: (sending) => set({ sending }),
  reconnected: () =>
    set((state) => ({
      sending: false,
      messages: [],
      loaded: false,
      runs: Object.fromEntries(
        Object.entries(state.runs).filter(([, run]) => run.status !== "running"),
      ),
    })),
  dispatch: (event) =>
    set((state) => {
      switch (event.type) {
        case "run.started": {
          const run: LiveRun = {
            id: event.data.run_id,
            sessionId: event.session_id ?? "",
            messageId: event.data.message_id,
            route: event.data.route,
            status: "running",
            steps: [],
            error: null,
          };
          return { runs: { ...state.runs, [run.id]: run } };
        }
        case "agent.step": {
          const run = state.runs[event.data.run_id];
          if (!run) return state;
          return {
            runs: {
              ...state.runs,
              [run.id]: {
                ...run,
                steps: [
                  ...run.steps,
                  {
                    id: event.data.step_id,
                    kind: event.data.kind,
                    text: event.data.text,
                    at: event.ts,
                  },
                ],
              },
            },
          };
        }
        case "tool.started":
        case "tool.finished": {
          const run = state.runs[event.data.run_id];
          if (!run) return state;
          const action = event.data.action;
          const text =
            event.type === "tool.started"
              ? "Started " + action.tool
              : (action.result_summary ?? action.error?.message ?? action.status);
          return {
            runs: {
              ...state.runs,
              [run.id]: {
                ...run,
                steps: [...run.steps, { id: event.id, kind: "tool", text, at: event.ts }],
              },
            },
          };
        }
        case "assistant.token": {
          const run = state.runs[event.data.run_id];
          if (!run || state.selectedSessionId !== run.sessionId) return state;
          const previous = state.messages.find((message) => message.id === event.data.message_id);
          const message: Message = previous
            ? { ...previous, content: previous.content + event.data.delta }
            : {
                id: event.data.message_id,
                session_id: run.sessionId,
                role: "assistant",
                content: event.data.delta,
                run_id: run.id,
                created_at: event.ts,
                meta: { route: run.route },
              };
          return {
            messages: state.messages.some((item) => item.id === message.id)
              ? state.messages.map((item) => (item.id === message.id ? message : item))
              : [...state.messages, message],
          };
        }
        case "assistant.done": {
          const message = event.data.message;
          if (state.selectedSessionId !== message.session_id) return state;
          return {
            messages: state.messages.some((item) => item.id === message.id)
              ? state.messages.map((item) => (item.id === message.id ? message : item))
              : [...state.messages, message],
          };
        }
        case "run.finished": {
          const run = state.runs[event.data.run_id];
          if (!run) return state;
          return {
            sending: false,
            runs: {
              ...state.runs,
              [run.id]: {
                ...run,
                status: event.data.status,
                error: event.data.error?.message ?? null,
              },
            },
          };
        }
        case "session.updated":
          return {
            sessions: state.sessions.map((session) =>
              session.id === event.data.session.id ? event.data.session : session,
            ),
          };
        default:
          return state;
      }
    }),
}));
