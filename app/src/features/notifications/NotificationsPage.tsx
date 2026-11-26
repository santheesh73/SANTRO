import { useCallback, useEffect, useMemo, useState } from "react";
import { createCoreClient } from "../../api/client";
import { useConnection } from "../../stores/connection";
import type { components } from "../../api/schema";
type Notice = components["schemas"]["Notification"];

export function NotificationsPage({ token }: { token: string | null }) {
  const online = useConnection((state) => state.phase === "online");
  const client = useMemo(() => createCoreClient(() => token), [token]);
  const [items, setItems] = useState<Notice[]>([]);
  const [unread, setUnread] = useState(false);
  const [cursor, setCursor] = useState<string | null>(null);
  const [problem, setProblem] = useState("");
  const [desktopAlerts, setDesktopAlerts] = useState(
    () => localStorage.getItem("santro.desktop-notifications") === "enabled",
  );
  const load = useCallback(
    async (append = false, next = "") => {
      if (!online) return;
      const { data, error } = await client.GET("/api/v1/notifications", {
        params: { query: { unread: unread || undefined, limit: 50, cursor: next || undefined } },
      });
      if (error) setProblem(error.error.message);
      else if (data) {
        setItems((current) => (append ? [...current, ...data.items] : data.items));
        setCursor(data.next_cursor);
      }
    },
    [client, online, unread],
  );
  useEffect(() => {
    void load();
  }, [load]);
  useEffect(() => {
    function onNotice(event: Event) {
      const notice = (event as CustomEvent<Notice>).detail;
      if (notice)
        setItems((current) => [notice, ...current.filter((item) => item.id !== notice.id)]);
    }
    window.addEventListener("santro:notification", onNotice);
    return () => window.removeEventListener("santro:notification", onNotice);
  }, []);
  async function markRead(item: Notice) {
    if (item.read) return;
    const { data, error } = await client.POST("/api/v1/notifications/{notification_id}/read", {
      params: { path: { notification_id: item.id } },
    });
    if (error) setProblem(error.error.message);
    else if (data)
      setItems((current) => current.map((entry) => (entry.id === data.id ? data : entry)));
  }
  async function enableDesktopAlerts() {
    if (!("Notification" in window))
      return setProblem("Desktop notifications are not supported in this webview.");
    const permission = await Notification.requestPermission();
    if (permission === "granted") {
      setDesktopAlerts(true);
      localStorage.setItem("santro.desktop-notifications", "enabled");
    } else setProblem("Desktop notification permission was not granted.");
  }
  return (
    <section className="data-page">
      <header className="page-heading">
        <div>
          <h1>Notifications</h1>
          <p>Updates and briefings from Santro.</p>
        </div>
      </header>
      <div className="memory-toolbar">
        <label className="notification-filter">
          <input
            type="checkbox"
            checked={unread}
            onChange={(event) => setUnread(event.target.checked)}
          />{" "}
          Unread only
        </label>
        <button
          className="secondary-button"
          onClick={() => void enableDesktopAlerts()}
          disabled={desktopAlerts}
        >
          {desktopAlerts ? "Desktop alerts enabled" : "Enable desktop alerts"}
        </button>
      </div>
      {problem && (
        <p role="alert" className="chat-error">
          {problem}
        </p>
      )}
      <div className="notice-list">
        {items.map((item) => (
          <button
            className="notice-card"
            key={item.id}
            data-read={item.read}
            onClick={() => void markRead(item)}
          >
            <span className="route-badge">{item.priority}</span>
            <span className="notice-copy">
              <b>{item.title}</b>
              <span>{item.body}</span>
              <small>
                {item.kind} · {new Date(item.created_at).toLocaleString()}
              </small>
            </span>
            {!item.read && <i className="notice-unread" />}
          </button>
        ))}
      </div>
      {cursor && (
        <button className="secondary-button" onClick={() => void load(true, cursor)}>
          Load more
        </button>
      )}
      {online && !items.length && <p className="session-empty">No notifications.</p>}
    </section>
  );
}
