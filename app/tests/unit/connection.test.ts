import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { checkContract, ContractMismatch } from "../../src/api/client";
import type { SantroEvent } from "../../src/api/events";
import { decodeEvent, reconnectDelay, subscribeToCore } from "../../src/api/ws";
import { dispatchCoreEvent, useConnection } from "../../src/stores/connection";
import { resetVoice, useVoice } from "../../src/stores/voice";
import { normalMode } from "./fixtures/modes";

const envelope = {
  v: 1 as const,
  id: "evt_01",
  ts: "2026-11-22T13:20:05Z",
  session_id: null,
};

const hello: SantroEvent = {
  ...envelope,
  type: "hello",
  data: {
    contract_version: "1.0.0",
    server_version: "test-core",
    voice: { running: true, state: "idle", available: true, reason: null },
    pending_approvals: 2,
    active_mode: normalMode,
  },
};

class SocketStub {
  onmessage?: (event: MessageEvent) => void;
  onclose?: (event: CloseEvent) => void;
  readyState: number = WebSocket.OPEN;
  send = vi.fn();
  close(code = 1006) {
    this.readyState = WebSocket.CLOSED;
    this.onclose?.(new CloseEvent("close", { code }));
  }
  receive(event: SantroEvent) {
    this.onmessage?.(new MessageEvent("message", { data: JSON.stringify(event) }));
  }
}

function connect() {
  const sockets: SocketStub[] = [];
  const onEvent = vi.fn();
  const onOffline = vi.fn();
  const onMismatch = vi.fn();
  const openSocket = vi.fn(() => {
    const socket = new SocketStub();
    sockets.push(socket);
    return socket as unknown as WebSocket;
  });
  const stop = subscribeToCore({
    origin: "http://127.0.0.1:7777",
    connect: () => Promise.resolve("test-token"),
    openSocket,
    onEvent,
    onOffline,
    onMismatch,
  });
  return { sockets, stop, onEvent, onOffline, onMismatch, openSocket };
}

function at(sockets: SocketStub[], index: number) {
  const socket = sockets[index];
  if (!socket) throw new Error(`Expected socket ${index}`);
  return socket;
}

describe("contract connection", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("accepts additive versions and rejects a different major version", () => {
    expect(() => checkContract("1.12.2")).not.toThrow();
    expect(() => checkContract("2.0.0")).toThrow(ContractMismatch);
  });

  it("rejects malformed and unsupported events at the socket boundary", () => {
    expect(decodeEvent("bad json")).toBeNull();
    expect(decodeEvent(JSON.stringify({ ...hello, v: 2 }))).toBeNull();
    expect(decodeEvent(JSON.stringify({ ...hello, type: "future.event" }))).toBeNull();
    expect(decodeEvent(JSON.stringify({ ...hello, data: {} }))).toBeNull();
    expect(decodeEvent(JSON.stringify(hello))).toEqual(hello);
  });

  it("accepts added fields in known events", () => {
    const additive = {
      ...hello,
      data: { ...hello.data, contract_version: "1.1.0", future_field: true },
    };
    expect(decodeEvent(JSON.stringify(additive))).toEqual(additive);
  });

  it("reconnects with capped backoff and resets it after hello", async () => {
    const { sockets, stop, onOffline, openSocket } = connect();
    await vi.advanceTimersByTimeAsync(0);
    expect(openSocket.mock.calls).toHaveLength(1);
    at(sockets, 0).close(4401);
    expect(onOffline).toHaveBeenCalledWith(expect.stringContaining("access token"));
    await vi.advanceTimersByTimeAsync(1000);
    at(sockets, 1).close();
    await vi.advanceTimersByTimeAsync(1999);
    expect(sockets).toHaveLength(2);
    await vi.advanceTimersByTimeAsync(1);
    at(sockets, 2).receive(hello);
    at(sockets, 2).close();
    await vi.advanceTimersByTimeAsync(1000);
    expect(sockets).toHaveLength(4);
    expect([0, 1, 2, 3, 4, 10].map(reconnectDelay)).toEqual([1000, 2000, 4000, 8000, 10000, 10000]);
    stop();
    await vi.advanceTimersByTimeAsync(30_000);
    expect(sockets).toHaveLength(4);
  });

  it("waits for hello, sends heartbeats, and reconnects after prolonged silence", async () => {
    const { sockets, stop, onEvent } = connect();
    await vi.advanceTimersByTimeAsync(0);
    const socket = at(sockets, 0);
    socket.receive({ ...envelope, type: "voice.state", data: { state: "listening" } });
    expect(onEvent).not.toHaveBeenCalled();
    socket.receive(hello);
    await vi.advanceTimersByTimeAsync(20_000);
    expect(socket.send).toHaveBeenCalledWith('{"type":"ping"}');
    await vi.advanceTimersByTimeAsync(41_000);
    expect(sockets).toHaveLength(2);
    stop();
  });

  it("blocks and stops retrying when hello reports a different major", async () => {
    const { sockets, onEvent, onMismatch } = connect();
    await vi.advanceTimersByTimeAsync(0);
    at(sockets, 0).receive({ ...hello, data: { ...hello.data, contract_version: "2.0.0" } });
    expect(onMismatch).toHaveBeenCalledWith(expect.any(ContractMismatch));
    expect(onEvent).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(60_000);
    expect(sockets).toHaveLength(1);
  });
});

it("dispatches hello and voice updates while ignoring a level from the wrong source", () => {
  resetVoice();
  dispatchCoreEvent(hello);
  expect(useConnection.getState()).toMatchObject({
    phase: "online",
    coreVersion: "test-core",
    contract: "1.0.0",
    pendingApprovals: 2,
  });
  dispatchCoreEvent({ ...envelope, type: "voice.state", data: { state: "listening" } });
  dispatchCoreEvent({ ...envelope, type: "voice.level", data: { source: "mic", rms: 0.65 } });
  dispatchCoreEvent({ ...envelope, type: "voice.level", data: { source: "tts", rms: 0.25 } });
  expect(useVoice.getState()).toMatchObject({ status: { state: "listening" }, level: 0.65 });
  dispatchCoreEvent({ ...envelope, type: "voice.state", data: { state: "muted" } });
  expect(useVoice.getState()).toMatchObject({ status: { state: "muted" }, level: 0 });
});
