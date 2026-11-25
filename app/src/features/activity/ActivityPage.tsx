import { useEffect, useMemo, useState } from "react";
import { createCoreClient } from "../../api/client";
import { useConnection } from "../../stores/connection";
import type { components } from "../../api/schema";
type Action = components["schemas"]["Action"];
export function ActivityPage({ token }: { token: string | null }) {
  const online = useConnection((state) => state.phase === "online");
  const client = useMemo(() => createCoreClient(() => token), [token]);
  const [items, setItems] = useState<Action[]>([]);
  const [tool, setTool] = useState("");
  const [status, setStatus] = useState("");
  const [session, setSession] = useState("");
  const [selected, setSelected] = useState<Action | null>(null);
  useEffect(() => {
    if (!online) return;
    void client
      .GET("/api/v1/actions", {
        params: {
          query: {
            limit: 100,
            tool: tool || undefined,
            status: (status || undefined) as Action["status"] | undefined,
            session_id: session || undefined,
          },
        },
      })
      .then(({ data }) => {
        if (data) setItems(data.items);
      });
  }, [client, online, tool, status, session]);
  return (
    <section className="data-page">
      <header className="page-heading">
        <div>
          <h1>Activity</h1>
          <p>Recent tool actions and their outcomes.</p>
        </div>
      </header>
      <div className="memory-toolbar">
        <input
          aria-label="Filter by tool"
          placeholder="Tool name"
          value={tool}
          onChange={(e) => setTool(e.target.value)}
        />
        <select
          aria-label="Filter by status"
          value={status}
          onChange={(e) => setStatus(e.target.value)}
        >
          <option value="">All statuses</option>
          {["running", "succeeded", "failed", "denied", "cancelled"].map((x) => (
            <option key={x}>{x}</option>
          ))}
        </select>
        <input
          aria-label="Filter by session"
          placeholder="Session ID"
          value={session}
          onChange={(e) => setSession(e.target.value)}
        />
      </div>
      <div className="activity-list">
        {items.map((item) => (
          <button className="activity-row" key={item.id} onClick={() => setSelected(item)}>
            <span>
              <b>{item.tool}</b>
              <small>{item.started_at}</small>
            </span>
            <span className="route-badge">{item.status}</span>
            <span>{item.duration_ms == null ? "—" : `${item.duration_ms} ms`}</span>
            <span>{item.result_summary ?? item.error?.message ?? ""}</span>
          </button>
        ))}
      </div>
      {selected && (
        <div
          className="activity-detail"
          role="dialog"
          aria-modal="true"
          aria-label="Action details"
        >
          <button className="dialog-close" onClick={() => setSelected(null)}>
            Close
          </button>
          <h2>{selected.tool}</h2>
          <p>Run: {selected.run_id ?? "—"}</p>
          <p>Session: {selected.session_id ?? "—"}</p>
          <pre>{JSON.stringify(selected.args, null, 2)}</pre>
          {selected.error && <pre>{JSON.stringify(selected.error, null, 2)}</pre>}
        </div>
      )}
    </section>
  );
}
