import { CheckCircle2, CircleSlash, Clock, XCircle } from "lucide-react";
import { useEffect, useState } from "react";
import { useCoreClient } from "../../api/useCoreClient";
import type { Approval } from "../../stores/approvals";
import { useApprovals } from "../../stores/approvals";
import { useConnection } from "../../stores/connection";
import { ApprovalCard } from "./ApprovalCard";

const OUTCOME = {
  approved: { icon: CheckCircle2, label: "Approved" },
  denied: { icon: XCircle, label: "Denied" },
  expired: { icon: Clock, label: "Expired" },
  pending: { icon: CircleSlash, label: "Pending" },
} as const;

export function ApprovalsPage() {
  const online = useConnection((state) => state.phase === "online");
  const client = useCoreClient();
  const pending = useApprovals((state) => state.pending);
  const resolvedLive = useApprovals((state) => state.resolved);
  const [history, setHistory] = useState<Approval[]>([]);
  const [problem, setProblem] = useState("");

  useEffect(() => {
    if (!online) return;
    void client
      .GET("/api/v1/approvals", { params: { query: { limit: 30 } } })
      .then(({ data, error }) => {
        setProblem(error ? `Couldn't load recent decisions: ${error.error.message}` : "");
        if (data) setHistory(data.items.filter((a) => a.status !== "pending"));
      });
  }, [client, online, resolvedLive]);

  const recent = [
    ...resolvedLive,
    ...history.filter((h) => !resolvedLive.some((r) => r.id === h.id)),
  ]
    .sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at))
    .slice(0, 20);

  return (
    <section className="data-page">
      <header className="page-heading">
        <div>
          <h1>Approvals</h1>
          <p>Actions waiting for your go-ahead. Nothing here runs until you approve it.</p>
        </div>
      </header>
      {problem && (
        <p role="alert" className="chat-error">
          {problem}
        </p>
      )}
      <section aria-labelledby="pending-title" className="approval-list">
        <h2 id="pending-title" className="section-title">
          Waiting {pending.length > 0 && <span className="nav-count">{pending.length}</span>}
        </h2>
        {pending.map((approval) => (
          <ApprovalCard key={approval.id} approval={approval} headingLevel={3} />
        ))}
        {!pending.length && online && <p className="session-empty">Nothing waiting for you.</p>}
      </section>
      {recent.length > 0 && (
        <section aria-labelledby="recent-title">
          <h2 id="recent-title" className="section-title">
            Recent decisions
          </h2>
          <ul className="decision-list">
            {recent.map((approval) => {
              const { icon: Icon, label } = OUTCOME[approval.status];
              return (
                <li key={approval.id} data-status={approval.status}>
                  <Icon size={16} aria-hidden />
                  <code>{approval.tool}</code>
                  <span>{label}</span>
                  {approval.resolved_by && <small>via {approval.resolved_by}</small>}
                  <small>{new Date(approval.created_at).toLocaleTimeString()}</small>
                </li>
              );
            })}
          </ul>
        </section>
      )}
    </section>
  );
}
