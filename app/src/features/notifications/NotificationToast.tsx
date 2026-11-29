import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router";
import type { components } from "../../api/schema";
import { desktop, showMainWindow, showNative } from "../../desktop/bridge";
import { usePrefs } from "../../desktop/prefs";
import { deliveryFor, mapNotification, noticeRoute } from "./notificationMapper";

type Notice = components["schemas"]["Notification"];

// The desktop notification plugin doesn't report clicks, but clicking one brings Santro to the
// front: if that happens soon after, open that notification.
const FOCUS_WINDOW_MS = 60_000;

export function NotificationToast() {
  const [notice, setNotice] = useState<Notice | null>(null);
  const navigate = useNavigate();
  const lastNative = useRef<{ id: string; at: number } | null>(null);

  useEffect(() => {
    function show(event: Event) {
      const item = (event as CustomEvent<Notice>).detail;
      if (!item) return;
      const delivery = deliveryFor(item, {
        focused: document.hasFocus(),
        nativeEnabled: usePrefs.getState().nativeAlerts,
      });
      if (delivery.toast) {
        setNotice(item);
        window.setTimeout(
          () => setNotice((current) => (current?.id === item.id ? null : current)),
          item.priority === "high" ? 12_000 : 7000,
        );
      }
      if (delivery.native) {
        const { route, ...options } = mapNotification(item);
        lastNative.current = { id: item.id, at: Date.now() };
        void showNative(options, () => {
          void showMainWindow();
          navigate(route);
        });
      }
    }
    function focused() {
      const last = lastNative.current;
      if (desktop() && last && Date.now() - last.at < FOCUS_WINDOW_MS) {
        navigate(noticeRoute({ id: last.id }));
      }
      lastNative.current = null;
    }
    window.addEventListener("santro:notification", show);
    window.addEventListener("focus", focused);
    return () => {
      window.removeEventListener("santro:notification", show);
      window.removeEventListener("focus", focused);
    };
  }, [navigate]);

  if (!notice) return null;
  return (
    <button
      className="notification-toast"
      data-priority={notice.priority}
      onClick={() => {
        navigate(noticeRoute(notice));
        setNotice(null);
      }}
    >
      <b>{notice.title}</b>
      <span>{notice.body}</span>
      <small>{notice.priority} priority · Open</small>
    </button>
  );
}
