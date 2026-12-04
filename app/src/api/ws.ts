import { checkContract, ContractMismatch, eventsUrl } from "./client";
import type { SantroEvent } from "./events";
import isSantroEvent from "./events-validator.js";

const pingInterval = 20_000;
const maxSilence = 60_000;
const helloTimeout = 5_000;

export function reconnectDelay(attempt: number) {
  return Math.min(1000 * 2 ** attempt, 10_000);
}

export function decodeEvent(data: unknown): SantroEvent | null {
  if (typeof data !== "string") return null;
  try {
    const value: unknown = JSON.parse(data);
    return isSantroEvent(value) ? value : null;
  } catch {
    return null;
  }
}

type Options = {
  origin: string;
  connect: () => Promise<string>;
  onEvent: (event: SantroEvent) => void;
  onOffline: (reason: string) => void;
  onMismatch: (error: ContractMismatch) => void;
  openSocket?: (url: string) => WebSocket;
};

export function subscribeToCore(options: Options) {
  let current: WebSocket | undefined;
  let stopped = false;
  let attempt = 0;
  let retry: ReturnType<typeof setTimeout> | undefined;
  let greeting: ReturnType<typeof setTimeout> | undefined;
  let heartbeat: ReturnType<typeof setInterval> | undefined;

  function clearConnectionTimers() {
    clearTimeout(greeting);
    clearInterval(heartbeat);
  }

  function stop() {
    stopped = true;
    clearTimeout(retry);
    clearConnectionTimers();
    current?.close();
    current = undefined;
  }

  function offline(reason: string) {
    if (stopped) return;
    options.onOffline(reason);
    retry = setTimeout(() => void connect(), reconnectDelay(attempt));
    attempt += 1;
  }

  function failure(error: unknown) {
    if (stopped) return;
    if (error instanceof ContractMismatch) {
      stop();
      options.onMismatch(error);
      return;
    }
    offline(error instanceof Error ? error.message : "Could not connect to Santro Core.");
  }

  async function connect() {
    let socket: WebSocket;
    try {
      const token = await options.connect();
      if (stopped) return;
      const url = eventsUrl(options.origin, token);
      socket = options.openSocket?.(url) ?? new WebSocket(url);
    } catch (error) {
      failure(error);
      return;
    }
    current = socket;
    let receivedHello = false;
    let lastActivity = Date.now();

    greeting = setTimeout(() => socket.close(), helloTimeout);

    socket.onmessage = (message: MessageEvent<unknown>) => {
      if (current !== socket || stopped) return;
      const event = decodeEvent(message.data);
      if (!event) return;
      lastActivity = Date.now();
      if (!receivedHello) {
        if (event.type !== "hello") return;
        try {
          checkContract(event.data.contract_version);
        } catch (error) {
          if (error instanceof ContractMismatch) {
            failure(error);
          } else {
            socket.close();
          }
          return;
        }
        receivedHello = true;
        attempt = 0;
        clearTimeout(greeting);
        heartbeat = setInterval(() => {
          if (Date.now() - lastActivity >= maxSilence) {
            socket.close();
          } else if (socket.readyState === WebSocket.OPEN) {
            socket.send(JSON.stringify({ type: "ping" }));
          }
        }, pingInterval);
      } else if (event.type === "hello") {
        return;
      }
      options.onEvent(event);
    };
    socket.onerror = () => socket.close();
    socket.onclose = (event) => {
      if (current !== socket) return;
      current = undefined;
      clearConnectionTimers();
      offline(
        event.code === 4401
          ? "Core rejected the access token. Update it in Settings."
          : "The connection to Santro Core closed.",
      );
    };
  }

  void connect();
  return stop;
}
