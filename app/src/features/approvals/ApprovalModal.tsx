import { useEffect, useMemo, useState } from "react";
import { createCoreClient } from "../../api/client";
import type { components } from "../../api/schema";
type Approval = components["schemas"]["Approval"];
export function ApprovalModal({ token }: { token: string | null }) {
  const client = useMemo(() => createCoreClient(() => token), [token]);
  const [item, setItem] = useState<Approval | null>(null);
  const [remaining, setRemaining] = useState(0);
  useEffect(() => {
    const requested = (event: Event) => setItem((event as CustomEvent<Approval>).detail);
    const resolved = (event: Event) => {
      const a = (event as CustomEvent<Approval>).detail;
      setItem((current) => (current?.id === a?.id ? null : current));
    };
    window.addEventListener("santro:approval.requested", requested);
    window.addEventListener("santro:approval.resolved", resolved);
    return () => {
      window.removeEventListener("santro:approval.requested", requested);
      window.removeEventListener("santro:approval.resolved", resolved);
    };
  }, []);
  useEffect(() => {
    if (!item) return;
    const tick = () =>
      setRemaining(Math.max(0, Math.ceil((Date.parse(item.expires_at) - Date.now()) / 1000)));
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => window.clearInterval(timer);
  }, [item]);
  async function decide(decision: "approve" | "deny") {
    if (!item) return;
    const { error } = await client.POST("/api/v1/approvals/{approval_id}", {
      params: { path: { approval_id: item.id } },
      body: { decision },
    });
    if (!error) setItem(null);
  }
  if (!item) return null;
  return (
    <div className="approval-scrim">
      <section
        role="alertdialog"
        aria-modal="true"
        aria-labelledby="approval-modal-title"
        className="approval-modal"
      >
        <h2 id="approval-modal-title">Approval requested: {item.tool}</h2>
        <p>{item.reason}</p>
        {item.tier === "dangerous" && (
          <p className="dangerous-note">Dangerous action · app-only approval required</p>
        )}
        <pre>{item.preview ?? JSON.stringify(item.args, null, 2)}</pre>
        <p>Expires in {remaining}s</p>
        <div className="fact-actions">
          <button className="secondary-button" onClick={() => void decide("deny")}>
            Deny
          </button>
          <button className="primary-button" onClick={() => void decide("approve")}>
            Approve
          </button>
        </div>
      </section>
    </div>
  );
}
