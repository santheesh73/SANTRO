import { isTauri, invoke } from "@tauri-apps/api/core";
import type { QueryClient } from "@tanstack/react-query";
import { create } from "zustand";
import { ContractMismatch, coreOrigin, createCoreClient, getHealth } from "../api/client";
import type { Health } from "../api/client";
import type { SantroEvent } from "../api/events";
import { subscribeToCore } from "../api/ws";
import { resetVoice, useVoice } from "./voice";
import { resetMode, useMode } from "./mode";
import { useApprovals } from "./approvals";
import { useRuns } from "./runs";
import { dispatchCaption } from "./captions";

type Connection = {
  phase: "connecting" | "online" | "offline" | "mismatch";
  health: Health | null;
  coreVersion: string | null;
  contract: string | null;
  pendingApprovals: number;
  problem: string | null;
};

const initial: Connection = {
  phase: "connecting",
  health: null,
  coreVersion: null,
  contract: null,
  pendingApprovals: 0,
  problem: null,
};

export const useConnection = create<Connection>(() => initial);
let connectionSequence = 0;
// The token in use: the manual override, or the one Tauri read from SANTRO_HOME/auth_token.
// Kept in memory only (never in React state, storage or logs).
let activeToken: string | null = null;

/** The token every REST call should send (see `useCoreClient`). */
export function coreToken(): string | null {
  return activeToken;
}

export function dispatchCoreEvent(event: SantroEvent) {
  useRuns.getState().dispatch(event);
  dispatchCaption(event);
  if (event.type === "memory.updated") {
    window.dispatchEvent(new CustomEvent("santro:memory.updated", { detail: event.data }));
  }
  if (event.type === "settings.updated") {
    window.dispatchEvent(new CustomEvent("santro:settings.updated", { detail: event.data }));
  }
  if (event.type === "approval.requested") useApprovals.getState().requested(event.data.approval);
  if (event.type === "approval.resolved") useApprovals.getState().resolve(event.data.approval);
  if (event.type === "tool.started" || event.type === "tool.finished") {
    window.dispatchEvent(new CustomEvent("santro:action", { detail: event.data.action }));
  }
  if (event.type === "notification") {
    window.dispatchEvent(
      new CustomEvent("santro:notification", { detail: event.data.notification }),
    );
  }
  switch (event.type) {
    case "hello":
      useRuns.getState().reconnected();
      useConnection.setState({
        phase: "online",
        contract: event.data.contract_version,
        coreVersion: event.data.server_version,
        pendingApprovals: event.data.pending_approvals,
        problem: null,
      });
      useVoice.setState({ status: event.data.voice, level: 0 });
      useMode.getState().setActive(event.data.active_mode);
      break;
    case "mode.changed":
      useMode.getState().setActive(event.data.mode);
      break;
    case "voice.state":
      useVoice.setState(({ status }) => ({
        status: { ...status, state: event.data.state },
        level: 0,
      }));
      break;
    case "voice.level":
      useVoice.setState(({ status, level }) => ({
        level:
          (status.state === "listening" && event.data.source === "mic") ||
          (status.state === "speaking" && event.data.source === "tts")
            ? event.data.rms
            : level,
      }));
      break;
    default:
      break;
  }
}

async function readToken(override: string | null) {
  if (override) return override;
  if (!isTauri()) return null;
  return invoke<string | null>("get_token");
}

export function startConnection(queryClient: QueryClient, override: string | null) {
  const connectionId = ++connectionSequence;
  const controller = new AbortController();
  const client = createCoreClient(() => override);

  activeToken = override;
  useConnection.setState(initial);
  resetVoice();
  resetMode();

  function mismatch(error: ContractMismatch) {
    clearInterval(healthPoll);
    stopSocket();
    resetVoice();
    useConnection.setState({ phase: "mismatch", contract: error.received, problem: error.message });
  }

  async function probe() {
    try {
      const health = await queryClient.fetchQuery({
        queryKey: ["health", connectionId],
        queryFn: () => getHealth(client, controller.signal),
        retry: false,
        gcTime: 0,
      });
      if (!controller.signal.aborted) useConnection.setState({ health });
    } catch (error) {
      if (!controller.signal.aborted) useConnection.setState({ health: null });
      throw error;
    }
  }

  const healthPoll = setInterval(() => {
    if (useConnection.getState().phase === "online") return;
    void probe().catch((error: unknown) => {
      if (!controller.signal.aborted && error instanceof ContractMismatch) mismatch(error);
    });
  }, 3000);

  const stopSocket = subscribeToCore({
    origin: coreOrigin,
    connect: async () => {
      await probe();
      let token: string | null;
      try {
        token = await readToken(override);
      } catch {
        throw new Error("Could not read the core access token. Enter it in Settings.");
      }
      if (!token) throw new Error("Add the core access token in Settings to connect.");
      if (connectionId === connectionSequence) activeToken = token;
      return token;
    },
    onEvent: dispatchCoreEvent,
    onOffline(problem) {
      resetVoice();
      useConnection.setState({
        phase: "offline",
        problem: useConnection.getState().health ? problem : null,
      });
    },
    onMismatch: mismatch,
  });

  return () => {
    controller.abort();
    stopSocket();
    clearInterval(healthPoll);
  };
}
