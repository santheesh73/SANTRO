import { describe, expect, it } from "vitest";
import type { components } from "../../src/api/schema";
import { trayStateFor } from "../../src/desktop/bridge";
import {
  deliveryFor,
  mapNotification,
  noticeRoute,
} from "../../src/features/notifications/notificationMapper";

const notice: components["schemas"]["Notification"] = {
  id: "ntf_1",
  kind: "job",
  title: "New role",
  body: "A job matched your search.",
  priority: "high",
  link: null,
  created_at: "2026-11-26T12:00:00Z",
  read: false,
  delivered_via: ["app"],
};

describe("notification mapper", () => {
  it("links native notices to their item and keeps only high priority audible", () => {
    expect(mapNotification(notice)).toEqual({
      title: notice.title,
      body: notice.body,
      tag: notice.id,
      silent: false,
      route: "/notifications?focus=ntf_1",
    });
    expect(mapNotification({ ...notice, priority: "normal" }).silent).toBe(true);
    expect(noticeRoute({ id: "ntf_a b" })).toBe("/notifications?focus=ntf_a%20b");
  });

  it("delivers by priority, focus and the user's opt-in", () => {
    const on = { nativeEnabled: true };
    expect(deliveryFor({ priority: "high" }, { ...on, focused: true })).toEqual({
      native: true,
      toast: true,
      sound: true,
    });
    expect(deliveryFor({ priority: "normal" }, { ...on, focused: false })).toEqual({
      native: true,
      toast: false,
      sound: false,
    });
    expect(deliveryFor({ priority: "normal" }, { ...on, focused: true })).toEqual({
      native: false,
      toast: true,
      sound: false,
    });
    expect(deliveryFor({ priority: "normal" }, { nativeEnabled: false, focused: false })).toEqual({
      native: false,
      toast: true,
      sound: false,
    });
    expect(deliveryFor({ priority: "low" }, { ...on, focused: false })).toEqual({
      native: false,
      toast: false,
      sound: false,
    });
    expect(deliveryFor({ priority: "high" }, { nativeEnabled: false, focused: false }).native).toBe(
      false,
    );
  });

  it("maps voice state to the tray icon", () => {
    expect(trayStateFor("listening", true)).toBe("listening");
    expect(trayStateFor("idle", false)).toBe("off");
    expect(trayStateFor("disabled", true)).toBe("off");
    expect(trayStateFor("muted", true)).toBe("muted");
  });
});
