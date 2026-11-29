import type { components } from "../../api/schema";
type Notice = components["schemas"]["Notification"];
export function mapNotification(notice: Notice) {
  return {
    title: notice.title,
    body: notice.body,
    tag: notice.id,
    silent: notice.priority !== "high",
    route: "/notifications" as const,
  };
}
