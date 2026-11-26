import { describe, expect, it } from "vitest";
import { mapNotification } from "../../src/features/notifications/notificationMapper";
import type { components } from "../../src/api/schema";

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
  it("keeps high priority native notices audible and links back to the app", () => {
    expect(mapNotification(notice)).toEqual({
      title: notice.title,
      body: notice.body,
      tag: notice.id,
      silent: false,
      route: "/notifications",
    });
  });
  it("marks lower priority notices silent", () => {
    expect(mapNotification({ ...notice, priority: "normal" }).silent).toBe(true);
  });
});
