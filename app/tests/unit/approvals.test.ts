import { beforeEach, describe, expect, it } from "vitest";
import {
  appOnlyReason,
  diffLines,
  emailPreview,
  formatCountdown,
  previewKind,
  quoteArg,
  secondsLeft,
  shellCommand,
} from "../../src/features/approvals/preview";
import { nextForModal, useApprovals } from "../../src/stores/approvals";
import type { Approval } from "../../src/stores/approvals";

function approval(overrides: Partial<Approval> = {}): Approval {
  return {
    id: "apr_1",
    run_id: "run_1",
    session_id: "ses_1",
    action_id: "act_1",
    tool: "github.create_issue",
    args: { repo: "a/b", title: "t" },
    tier: "write",
    untrusted_origin: false,
    reason: "You asked me to.",
    preview: null,
    voice_allowed: true,
    status: "pending",
    created_at: "2026-11-29T10:00:00Z",
    expires_at: "2026-11-29T10:05:00Z",
    resolved_by: null,
    ...overrides,
  };
}

describe("approval previews", () => {
  it("picks a renderer per action", () => {
    expect(previewKind(approval({ tool: "google.send_email", args: { to: ["a@b.c"] } }))).toBe(
      "email",
    );
    expect(previewKind(approval({ tool: "shell.run", args: { argv: ["git", "push"] } }))).toBe(
      "shell",
    );
    expect(
      previewKind(approval({ tool: "fs.write", preview: "--- a/x\n+++ b/x\n@@ -1 +1 @@" })),
    ).toBe("diff");
    expect(previewKind(approval({ tool: "fs.write", args: { path: "/x", content: "hi" } }))).toBe(
      "file",
    );
    expect(previewKind(approval())).toBe("json");
  });

  it("renders emails with list recipients", () => {
    const email = emailPreview(
      approval({
        tool: "google.send_email",
        args: { to: ["a@b.c", "d@e.f"], subject: "Hi", body: "Body", cc: ["x@y.z"] },
      }),
    );
    expect(email).toEqual({ to: "a@b.c, d@e.f", cc: "x@y.z", subject: "Hi", body: "Body" });
  });

  it("shows shell argv the way a shell would read it", () => {
    expect(quoteArg("status")).toBe("status");
    expect(quoteArg("two words")).toBe("'two words'");
    expect(quoteArg("it's")).toBe(`'it'\\''s'`);
    expect(
      shellCommand(
        approval({ args: { argv: ["git", "commit", "-m", "fix bug"], cwd: "~/code/santro" } }),
      ),
    ).toEqual({ command: "git commit -m 'fix bug'", cwd: "~/code/santro" });
  });

  it("classifies diff lines", () => {
    expect(diffLines("@@ -1 +1 @@\n-old\n+new\n same").map((l) => l.kind)).toEqual([
      "hunk",
      "remove",
      "add",
      "context",
    ]);
  });

  it("counts down and says why only the app can approve", () => {
    const now = Date.parse("2026-11-29T10:04:30Z");
    expect(secondsLeft("2026-11-29T10:05:00Z", now)).toBe(30);
    expect(secondsLeft("2026-11-29T10:00:00Z", now)).toBe(0);
    expect(formatCountdown(125)).toBe("2:05");
    expect(formatCountdown(9)).toBe("9s");
    expect(appOnlyReason(approval())).toBeNull();
    expect(appOnlyReason(approval({ tier: "dangerous" }))).toMatch(/Dangerous/);
    expect(appOnlyReason(approval({ untrusted_origin: true }))).toMatch(/outside content/);
  });
});

describe("approvals store", () => {
  beforeEach(() => useApprovals.getState().reset());

  it("queues oldest first, resolves, and skips deferred ones in the modal", () => {
    const { requested, resolve, defer } = useApprovals.getState();
    requested(approval({ id: "b", created_at: "2026-11-29T10:01:00Z" }));
    requested(approval({ id: "a", created_at: "2026-11-29T10:00:00Z" }));
    expect(useApprovals.getState().pending.map((a) => a.id)).toEqual(["a", "b"]);
    expect(nextForModal(useApprovals.getState())?.id).toBe("a");
    defer("a");
    expect(nextForModal(useApprovals.getState())?.id).toBe("b");
    resolve(approval({ id: "b", status: "approved" }));
    expect(useApprovals.getState().pending.map((a) => a.id)).toEqual(["a"]);
    expect(nextForModal(useApprovals.getState())).toBeNull();
    expect(useApprovals.getState().resolved[0]?.status).toBe("approved");
  });

  it("ignores a late duplicate request for something already resolved", () => {
    const { requested, resolve } = useApprovals.getState();
    resolve(approval({ id: "x", status: "expired" }));
    requested(approval({ id: "x" }));
    expect(useApprovals.getState().pending).toEqual([]);
  });

  it("seeds from REST after a reconnect", () => {
    useApprovals.getState().defer("gone");
    useApprovals.getState().seed([approval({ id: "p" }), approval({ id: "q", status: "denied" })]);
    expect(useApprovals.getState().pending.map((a) => a.id)).toEqual(["p"]);
    expect(useApprovals.getState().deferred).toEqual([]);
  });
});

describe("seeding races", () => {
  beforeEach(() => useApprovals.getState().reset());

  it("keeps an approval that arrived while the snapshot was loading", () => {
    const since = Date.now();
    useApprovals.getState().requested(approval({ id: "live" }));
    useApprovals.getState().seed([approval({ id: "old" })], since);
    expect(
      useApprovals
        .getState()
        .pending.map((a) => a.id)
        .sort(),
    ).toEqual(["live", "old"]);
  });

  it("drops stale ones from before the snapshot (resolved while offline)", () => {
    useApprovals.getState().requested(approval({ id: "stale" }));
    useApprovals.getState().seed([], Date.now() + 1);
    expect(useApprovals.getState().pending).toEqual([]);
  });
});
