import { useEffect, useState } from "react";
import { useNavigate } from "react-router";
import type { components } from "../../api/schema";
import { mapNotification } from "./notificationMapper";
type Notice = components["schemas"]["Notification"];

export function NotificationToast() {
  const [notice, setNotice] = useState<Notice | null>(null);
  const navigate = useNavigate();
  useEffect(() => {
    function show(event: Event) {
      const item = (event as CustomEvent<Notice>).detail;
      if (!item) return;
      setNotice(item);
      window.setTimeout(
        () => setNotice((current) => (current?.id === item.id ? null : current)),
        7000,
      );
      if (
        localStorage.getItem("santro.desktop-notifications") === "enabled" &&
        "Notification" in window &&
        Notification.permission === "granted"
      ) {
        const mapped = mapNotification(item);
        const { route, ...options } = mapped;
        const nativeNotice = new Notification(mapped.title, options);
        nativeNotice.onclick = () => {
          window.focus();
          navigate(route);
          nativeNotice.close();
        };
      }
    }
    window.addEventListener("santro:notification", show);
    return () => window.removeEventListener("santro:notification", show);
  }, [navigate]);
  if (!notice) return null;
  return (
    <button
      className="notification-toast"
      onClick={() => {
        navigate("/notifications");
        setNotice(null);
      }}
    >
      <b>{notice.title}</b>
      <span>{notice.body}</span>
      <small>{notice.priority} priority · Open notifications</small>
    </button>
  );
}
