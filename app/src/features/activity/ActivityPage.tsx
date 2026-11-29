import * as Dialog from "@radix-ui/react-dialog";
import { SkeletonRows } from "../../components/ui/Skeleton";
import { MessageSquare, TriangleAlert, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router";
import type { components } from "../../api/schema";
import { useCoreClient } from "../../api/useCoreClient";
import { useConnection } from "../../stores/connection";

type Action = components["schemas"]["Action"];
type Status = Action["status"];
type Session = components["schemas"]["Session"];
const STATUSES: Status[] = ["running", "succeeded", "failed", "denied", "cancelled"];
const PAGE = 50;

function duration(ms: number | null): string {
  if (ms == null) return "—";
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`;
}

function when(iso: string): string {
  const date = new Date(iso);
  const today = new Date().toDateString() === date.toDateString();
  return today ? date.toLocaleTimeString() : date.toLocaleString();
}

function ActionDetail({ action, onClose }: { action: Action | null; onClose: () => void }) {
  const navigate = useNavigate();
  return (
    <Dialog.Root open={action !== null} onOpenChange={(open) => !open && onClose()}>
      <Dialog.Portal>
        <Dialog.Overlay className="dialog-overlay" />
        <Dialog.Content className="drawer-content">
          {action && (
            <>
              <header className="drawer-head">
                <Dialog.Title>
                  <code>{action.tool}</code>
                </Dialog.Title>
                <Dialog.Close className="icon-button" aria-label="Close details">
                  <X size={18} />
                </Dialog.Close>
              </header>
              <Dialog.Description className="sr-only">Details of this action.</Dialog.Description>
              <dl className="detail-grid">
                <dt>Status</dt>
                <dd>
                  <span className="status-chip" data-status={action.status}>
                    {action.status}
                  </span>
                </dd>
                <dt>Tier</dt>
                <dd>
                  <span className="tier-badge" data-tier={action.tier}>
                    {action.tier}
                  </span>
                </dd>
                <dt>Started</dt>
                <dd>{new Date(action.started_at).toLocaleString()}</dd>
                <dt>Took</dt>
                <dd>{duration(action.duration_ms)}</dd>
                {action.result_summary && (
                  <>
                    <dt>Result</dt>
                    <dd>{action.result_summary}</dd>
                  </>
                )}
                {action.error && (
                  <>
                    <dt>Error</dt>
                    <dd className="detail-error">
                      <code>{action.error.code}</code> {action.error.message}
                    </dd>
                  </>
                )}
                <dt>Run</dt>
                <dd>
                  <code>{action.run_id ?? "—"}</code>
                </dd>
              </dl>
              {action.untrusted_origin && (
                <p className="untrusted-banner" role="note">
                  <TriangleAlert size={16} aria-hidden /> Triggered after reading outside content.
                </p>
              )}
              <h3>Arguments</h3>
              <pre className="detail-args">{JSON.stringify(action.args, null, 2)}</pre>
              {action.session_id && (
                <button
                  className="secondary-button"
                  onClick={() => navigate("/chat", { state: { sessionId: action.session_id } })}
                >
                  <MessageSquare size={14} /> Open conversation
                </button>
              )}
            </>
          )}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

export function ActivityPage() {
  const online = useConnection((state) => state.phase === "online");
  const client = useCoreClient();
  const [items, setItems] = useState<Action[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [problem, setProblem] = useState("");
  const [tool, setTool] = useState("");
  const [status, setStatus] = useState<Status | "">("");
  const [session, setSession] = useState("");
  const [toolNames, setToolNames] = useState<string[]>([]);
  const [sessions, setSessions] = useState<Session[]>([]);
  const [selected, setSelected] = useState<Action | null>(null);
  // Actions that arrive while a load is in flight are replayed on top of its result.
  const loadingSince = useRef<Action[] | null>(null);

  const load = useCallback(
    async (after: string | null = null) => {
      if (!online) return;
      setLoading(true);
      const seen: Action[] = [];
      loadingSince.current = seen;
      const { data, error } = await client.GET("/api/v1/actions", {
        params: {
          query: {
            limit: PAGE,
            cursor: after ?? undefined,
            tool: tool || undefined,
            status: status || undefined,
            session_id: session || undefined,
          },
        },
      });
      setLoading(false);
      if (loadingSince.current === seen) loadingSince.current = null;
      setProblem(error ? `Couldn't load activity: ${error.error.message}` : "");
      if (!data) return;
      setItems((current) => {
        const base = after ? [...current, ...data.items] : data.items;
        return seen.reduce(
          (list, action) => [action, ...list.filter((item) => item.id !== action.id)],
          base,
        );
      });
      setCursor(data.next_cursor ?? null);
    },
    [client, online, tool, status, session],
  );

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (!online) return;
    void client.GET("/api/v1/tools").then(({ data }) => {
      if (data) setToolNames(data.map((t) => t.name).sort());
    });
    void client.GET("/api/v1/sessions", { params: { query: { limit: 100 } } }).then(({ data }) => {
      if (data) setSessions(data.items);
    });
  }, [client, online]);

  // Live: tool.started / tool.finished update the list (only rows matching the filters).
  useEffect(() => {
    function onAction(event: Event) {
      const action = (event as CustomEvent<Action>).detail;
      if (!action) return;
      const matches =
        (!tool || action.tool === tool) &&
        (!status || action.status === status) &&
        (!session || action.session_id === session);
      if (matches) loadingSince.current?.push(action);
      setItems((current) => {
        const rest = current.filter((item) => item.id !== action.id);
        if (!matches) return rest;
        return current.some((item) => item.id === action.id)
          ? current.map((item) => (item.id === action.id ? action : item))
          : [action, ...rest];
      });
      setSelected((current) => (current?.id === action.id ? action : current));
    }
    window.addEventListener("santro:action", onAction);
    return () => window.removeEventListener("santro:action", onAction);
  }, [tool, status, session]);

  return (
    <section className="data-page">
      <header className="page-heading">
        <div>
          <h1>Activity</h1>
          <p>Every action Santro took, with its outcome. Newest first.</p>
        </div>
      </header>
      <div className="memory-toolbar activity-filters">
        <select aria-label="Filter by tool" value={tool} onChange={(e) => setTool(e.target.value)}>
          <option value="">All tools</option>
          {toolNames.map((name) => (
            <option key={name}>{name}</option>
          ))}
        </select>
        <select
          aria-label="Filter by status"
          value={status}
          onChange={(e) => setStatus(e.target.value as Status | "")}
        >
          <option value="">All outcomes</option>
          {STATUSES.map((value) => (
            <option key={value}>{value}</option>
          ))}
        </select>
        <select
          aria-label="Filter by conversation"
          value={session}
          onChange={(e) => setSession(e.target.value)}
        >
          <option value="">All conversations</option>
          {sessions.map((s) => (
            <option key={s.id} value={s.id}>
              {s.title}
            </option>
          ))}
        </select>
      </div>
      <table className="activity-table" aria-busy={loading}>
        <thead>
          <tr>
            <th scope="col">Tool</th>
            <th scope="col">Outcome</th>
            <th scope="col">When</th>
            <th scope="col">Took</th>
            <th scope="col">Result</th>
          </tr>
        </thead>
        <tbody>
          {items.map((item) => (
            <tr key={item.id}>
              <td>
                <button className="link-button" onClick={() => setSelected(item)}>
                  <code>{item.tool}</code>
                </button>
                {item.untrusted_origin && (
                  <TriangleAlert size={13} aria-label="after outside content" />
                )}
              </td>
              <td>
                <span className="status-chip" data-status={item.status}>
                  {item.status}
                </span>
              </td>
              <td>{when(item.started_at)}</td>
              <td>{duration(item.duration_ms)}</td>
              <td className="activity-result">
                {item.result_summary ?? item.error?.message ?? ""}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {problem && (
        <p role="alert" className="chat-error">
          {problem}
        </p>
      )}
      {!items.length && online && loading && <SkeletonRows label="Loading activity" />}
      {!items.length && online && !loading && !problem && (
        <p className="session-empty">
          {tool || status || session ? "No actions match." : "Santro hasn't done anything yet."}
        </p>
      )}
      {cursor && (
        <button className="secondary-button" disabled={loading} onClick={() => void load(cursor)}>
          Load more
        </button>
      )}
      <ActionDetail action={selected} onClose={() => setSelected(null)} />
    </section>
  );
}
