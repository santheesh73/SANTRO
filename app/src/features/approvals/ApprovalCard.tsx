import { Clock, ShieldAlert, TriangleAlert } from "lucide-react";
import { useEffect, useState } from "react";
import { useCoreClient } from "../../api/useCoreClient";
import type { Approval } from "../../stores/approvals";
import { useApprovals } from "../../stores/approvals";
import {
  appOnlyReason,
  diffLines,
  emailPreview,
  formatCountdown,
  previewKind,
  secondsLeft,
  shellCommand,
} from "./preview";

function useCountdown(expiresAt: string): number {
  const [left, setLeft] = useState(() => secondsLeft(expiresAt));
  useEffect(() => {
    setLeft(secondsLeft(expiresAt));
    const timer = window.setInterval(() => setLeft(secondsLeft(expiresAt)), 1000);
    return () => window.clearInterval(timer);
  }, [expiresAt]);
  return left;
}

export function ApprovalPreview({ approval }: { approval: Approval }) {
  const kind = previewKind(approval);
  if (kind === "email") {
    const email = emailPreview(approval);
    return (
      <dl className="approval-preview email-preview" aria-label="Email preview">
        <dt>To</dt>
        <dd>{email.to}</dd>
        {email.cc && (
          <>
            <dt>Cc</dt>
            <dd>{email.cc}</dd>
          </>
        )}
        <dt>Subject</dt>
        <dd>{email.subject}</dd>
        <dt className="sr-only">Body</dt>
        <dd className="email-body">{email.body}</dd>
      </dl>
    );
  }
  if (kind === "shell") {
    const { command, cwd } = shellCommand(approval);
    return (
      <div className="approval-preview shell-preview" aria-label="Command preview">
        {cwd && <small>in {cwd}</small>}
        <pre>
          <code>$ {command}</code>
        </pre>
      </div>
    );
  }
  if (kind === "diff") {
    return (
      <pre className="approval-preview diff-preview" aria-label="Change preview">
        {diffLines(approval.preview ?? "").map((line, index) => (
          <span key={index} data-kind={line.kind}>
            {line.text}
            {"\n"}
          </span>
        ))}
      </pre>
    );
  }
  if (kind === "file") {
    const args = approval.args as { path: string; content: string };
    return (
      <div className="approval-preview" aria-label="File preview">
        <small>Writes {args.path}</small>
        <pre>{args.content}</pre>
      </div>
    );
  }
  return (
    <pre className="approval-preview" aria-label="Details">
      {approval.preview ?? JSON.stringify(approval.args, null, 2)}
    </pre>
  );
}

export function ApprovalCard({
  approval,
  headingLevel = 2,
  onDecided,
  extraActions,
}: {
  approval: Approval;
  headingLevel?: 2 | 3;
  onDecided?: () => void;
  extraActions?: React.ReactNode;
}) {
  const client = useCoreClient();
  const resolve = useApprovals((state) => state.resolve);
  const left = useCountdown(approval.expires_at);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const expired = left === 0;
  const appOnly = appOnlyReason(approval);
  const Heading = headingLevel === 2 ? "h2" : "h3";
  const titleId = `approval-${approval.id}-title`;

  async function decide(decision: "approve" | "deny") {
    setBusy(true);
    const { data, error } = await client.POST("/api/v1/approvals/{approval_id}", {
      params: { path: { approval_id: approval.id } },
      body: { decision },
    });
    setBusy(false);
    if (error) {
      setProblem(
        error.error.code === "conflict" ? "Already decided elsewhere." : error.error.message,
      );
      return;
    }
    resolve(data);
    onDecided?.();
  }

  return (
    <article
      className="approval-card"
      data-tier={approval.tier}
      data-expired={expired || undefined}
      aria-labelledby={titleId}
    >
      <header className="approval-heading">
        <ShieldAlert size={18} aria-hidden />
        <Heading id={titleId}>
          Santro wants to run <code>{approval.tool}</code>
        </Heading>
        <span className="tier-badge" data-tier={approval.tier}>
          {approval.tier}
        </span>
        <span className="approval-timer" aria-live="off" data-urgent={left <= 30 || undefined}>
          <Clock size={14} aria-hidden />
          {expired ? "Expired" : formatCountdown(left)}
        </span>
      </header>
      {approval.untrusted_origin && (
        <p className="untrusted-banner" role="note">
          <TriangleAlert size={16} aria-hidden />
          This action was triggered by content from an email or web page. Make sure it's what you
          asked for.
        </p>
      )}
      <p className="approval-reason">{approval.reason}</p>
      <ApprovalPreview approval={approval} />
      <details className="approval-args">
        <summary>Exact arguments</summary>
        <pre>{JSON.stringify(approval.args, null, 2)}</pre>
      </details>
      {appOnly && <p className="app-only-note">{appOnly}</p>}
      {problem && (
        <p role="alert" className="chat-error">
          {problem}
        </p>
      )}
      <div className="approval-actions">
        {extraActions}
        <button
          className="secondary-button"
          disabled={busy || expired}
          onClick={() => void decide("deny")}
        >
          Deny
        </button>
        <button
          className="approve-button"
          disabled={busy || expired}
          onClick={() => void decide("approve")}
        >
          Approve
        </button>
      </div>
    </article>
  );
}
