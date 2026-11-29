// How a `notification` event (contract §5) reaches the user, by priority:
//   high   → native notification with sound (even when Santro is focused) + in-app toast
//   normal → native notification only when Santro isn't focused; a toast when it is
//   low    → only the Notifications page (no toast, no native popup)
// Native notifications also need the user's opt-in ("desktop alerts").
import type { components } from "../../api/schema";

type Notice = components["schemas"]["Notification"];

export type Delivery = { native: boolean; toast: boolean; sound: boolean };

export function deliveryFor(
  notice: Pick<Notice, "priority">,
  context: { focused: boolean; nativeEnabled: boolean },
): Delivery {
  const { focused, nativeEnabled } = context;
  switch (notice.priority) {
    case "high":
      return { native: nativeEnabled, toast: true, sound: true };
    case "normal":
      return { native: nativeEnabled && !focused, toast: focused || !nativeEnabled, sound: false };
    default:
      return { native: false, toast: false, sound: false };
  }
}

/** Where clicking a notification takes you: the Notifications page, on that item. */
export function noticeRoute(notice: Pick<Notice, "id">): string {
  return `/notifications?focus=${encodeURIComponent(notice.id)}`;
}

export function mapNotification(notice: Notice) {
  return {
    title: notice.title,
    body: notice.body,
    tag: notice.id,
    silent: notice.priority !== "high",
    route: noticeRoute(notice),
  };
}
