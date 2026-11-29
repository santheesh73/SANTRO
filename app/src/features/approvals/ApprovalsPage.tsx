import { useCallback, useEffect, useMemo, useState } from "react";
import { createCoreClient } from "../../api/client";
import { useConnection } from "../../stores/connection";
import type { components } from "../../api/schema";
type Approval = components["schemas"]["Approval"];

function Preview({ approval }: { approval: Approval }) {
  const args = approval.args as Record<string, unknown>;
  if (approval.tool.includes("email"))
    return (
      <div className="approval-preview">
        <b>To:</b> {String(args.to ?? "")}
        <br />
        <b>Subject:</b> {String(args.subject ?? "")}
        <pre>{String(args.body ?? approval.preview ?? "")}</pre>
      </div>
    );
  if (approval.tool.includes("shell"))
    return (
      <pre className="approval-preview">
        {String(args.command ?? approval.preview ?? JSON.stringify(args, null, 2))}
      </pre>
    );
  return (
    <pre className="approval-preview">{approval.preview ?? JSON.stringify(args, null, 2)}</pre>
  );
}

export function ApprovalsPage({ token }: { token: string | null }) {
  const online = useConnection((state) => state.phase === "online");
  const client = useMemo(() => createCoreClient(() => token), [token]);
  const [items, setItems] = useState<Approval[]>([]);
  const [problem, setProblem] = useState("");
  const load = useCallback(async () => {
    if (!online) return;
    const { data, error } = await client.GET("/api/v1/approvals", {
      params: { query: { status: "pending", limit: 50 } },
    });
    if (error) setProblem(error.error.message);
    else if (data) setItems(data.items);
  }, [client, online]);
  useEffect(() => {
    void load();
  }, [load]);
  useEffect(() => {
    const h = (event: Event) => {
      const approval = (event as CustomEvent<Approval>).detail;
      if (approval)
        setItems((current) => [approval, ...current.filter((x) => x.id !== approval.id)]);
    };
    window.addEventListener("santro:approval.requested", h);
    return () => window.removeEventListener("santro:approval.requested", h);
  }, []);
  async function decide(item: Approval, decision: "approve" | "deny") {
    const { data, error } = await client.POST("/api/v1/approvals/{approval_id}", {
      params: { path: { approval_id: item.id } },
      body: { decision },
    });
    if (error) setProblem(error.error.message);
    else if (data) setItems((current) => current.filter((x) => x.id !== data.id));
  }
  return (
    <section className="data-page">
      <header className="page-heading">
        <div>
          <h1>Approvals</h1>
          <p>Review actions that need your approval.</p>
        </div>
      </header>
      {problem && (
        <p role="alert" className="chat-error">
          {problem}
        </p>
      )}
      {items.map((item) => (
        <article className="approval-card" key={item.id}>
          <div className="approval-heading">
            <b>{item.tool}</b>
            <span className="route-badge">
              {item.tier}
              {item.tier === "dangerous" ? " · app-only" : ""}
            </span>
            <small>Expires {new Date(item.expires_at).toLocaleTimeString()}</small>
          </div>
          <p>{item.reason}</p>
          <Preview approval={item} />
          <div className="fact-actions">
            <button className="secondary-button" onClick={() => void decide(item, "deny")}>
              Deny
            </button>
            <button className="primary-button" onClick={() => void decide(item, "approve")}>
              Approve
            </button>
          </div>
        </article>
      ))}
      {!items.length && online && <p className="session-empty">No pending approvals.</p>}
    </section>
  );
}
