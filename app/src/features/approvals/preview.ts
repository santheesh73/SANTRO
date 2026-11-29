// How to show what an approval would do. Pure functions, so they are unit-tested directly.
import type { Approval } from "../../stores/approvals";

export type PreviewKind = "email" | "shell" | "diff" | "file" | "json";

export type EmailPreview = { to: string; cc: string; subject: string; body: string };
export type DiffLine = { kind: "add" | "remove" | "hunk" | "context"; text: string };

const EMAIL_TOOL = /(^|\.)(send_email|draft_email|reply_email|gmail_send\w*)$/;
const DIFF_START = /^(--- |\+\+\+ |@@ )/m;

function list(value: unknown): string {
  if (Array.isArray(value)) return value.map(String).join(", ");
  return value == null ? "" : String(value);
}

export function previewKind(approval: Pick<Approval, "tool" | "args" | "preview">): PreviewKind {
  const args = approval.args as Record<string, unknown>;
  if (EMAIL_TOOL.test(approval.tool) || ("to" in args && "subject" in args)) return "email";
  if (approval.tool === "shell.run" || Array.isArray(args.argv) || typeof args.command === "string")
    return "shell";
  if (approval.preview && DIFF_START.test(approval.preview)) return "diff";
  if (typeof args.path === "string" && typeof args.content === "string") return "file";
  return "json";
}

export function emailPreview(approval: Pick<Approval, "args" | "preview">): EmailPreview {
  const args = approval.args as Record<string, unknown>;
  return {
    to: list(args.to),
    cc: list(args.cc),
    subject: list(args.subject),
    body: typeof args.body === "string" ? args.body : (approval.preview ?? ""),
  };
}

/** Quote an argument the way a POSIX shell would need it, for display only. */
export function quoteArg(arg: string): string {
  if (arg === "") return "''";
  return /^[\w@%+=:,./~-]+$/.test(arg) ? arg : `'${arg.replaceAll("'", `'\\''`)}'`;
}

export function shellCommand(approval: Pick<Approval, "args" | "preview">): {
  command: string;
  cwd: string | null;
} {
  const args = approval.args as Record<string, unknown>;
  const cwd = typeof args.cwd === "string" ? args.cwd : null;
  if (Array.isArray(args.argv))
    return { command: args.argv.map(String).map(quoteArg).join(" "), cwd };
  if (typeof args.command === "string") return { command: args.command, cwd };
  return { command: approval.preview ?? "", cwd };
}

export function diffLines(text: string): DiffLine[] {
  return text.split("\n").map((line) => {
    if (line.startsWith("@@")) return { kind: "hunk", text: line };
    if (line.startsWith("+") && !line.startsWith("+++")) return { kind: "add", text: line };
    if (line.startsWith("-") && !line.startsWith("---")) return { kind: "remove", text: line };
    return { kind: "context", text: line };
  });
}

/** Seconds left before `expires_at` (never negative). */
export function secondsLeft(expiresAt: string, now = Date.now()): number {
  return Math.max(0, Math.ceil((Date.parse(expiresAt) - now) / 1000));
}

export function formatCountdown(seconds: number): string {
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return m ? `${m}:${String(s).padStart(2, "0")}` : `${s}s`;
}

/** Why only the app may approve this one (null if voice/Telegram can too). */
export function appOnlyReason(
  approval: Pick<Approval, "tier" | "untrusted_origin">,
): string | null {
  if (approval.tier === "dangerous") return "Dangerous action: approve it here in the app.";
  if (approval.untrusted_origin) return "Based on outside content: approve it here in the app.";
  return null;
}
