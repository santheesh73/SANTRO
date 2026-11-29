import { useCallback, useEffect, useState } from "react";
import { useSearchParams } from "react-router";
import { requestNativeAlerts } from "../../desktop/bridge";
import { usePrefs } from "../../desktop/prefs";
import { SkeletonRows } from "../../components/ui/Skeleton";
import { useCoreClient } from "../../api/useCoreClient";
import { useConnection } from "../../stores/connection";
import type { components } from "../../api/schema";
type Notice = components["schemas"]["Notification"];

export function NotificationsPage() {
  const online = useConnection((state) => state.phase === "online");
  const client = useCoreClient();
  const [items, setItems] = useState<Notice[]>([]);
  const [unread, setUnread] = useState(false);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [problem, setProblem] = useState("");
  const desktopAlerts = usePrefs((state) => state.nativeAlerts);
  const [params] = useSearchParams();
  const focusId = params.get("focus");
  const load = useCallback(
    async (append = false, next = "") => {
      if (!online) return;
      const { data, error } = await client.GET("/api/v1/notifications", {
        params: { query: { unread: unread || undefined, limit: 50, cursor: next || undefined } },
      });
      setLoaded(true);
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
  async function toggleDesktopAlerts() {
    if (desktopAlerts) return usePrefs.getState().setNativeAlerts(false);
    if (await requestNativeAlerts()) {
      setProblem("");
      await usePrefs.getState().setNativeAlerts(true);
    } else
      setProblem(
        "Desktop notifications aren't allowed. Check your system's notification settings.",
      );
  }
  // Opened from a notification: show that item, and count it as read.
  useEffect(() => {
    if (!focusId) return;
    const item = items.find((entry) => entry.id === focusId);
    if (!item) return;
    document.getElementById(`notice-${focusId}`)?.scrollIntoView({ block: "center" });
    void markRead(item);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- once per focused item
  }, [focusId, items.length]);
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
          aria-pressed={desktopAlerts}
          onClick={() => void toggleDesktopAlerts()}
        >
          {desktopAlerts ? "Desktop alerts on" : "Enable desktop alerts"}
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
            id={`notice-${item.id}`}
            data-read={item.read}
            data-focused={item.id === focusId || undefined}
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
      {online && !items.length && !loaded && <SkeletonRows label="Loading notifications" />}
      {online && !items.length && loaded && <p className="session-empty">No notifications.</p>}
    </section>
  );
}
