import { create } from "zustand";
import type { components } from "../api/schema";

export type Approval = components["schemas"]["Approval"];

type Approvals = {
  /** Pending approvals, oldest first (the modal shows the head of the queue). */
  pending: Approval[];
  /** Recently resolved ones this session, newest first (for "what just happened"). */
  resolved: Approval[];
  /** Approvals the user chose to review later: the modal skips them, the page still lists them. */
  deferred: string[];
  /** When each pending approval arrived over the WebSocket (ms since epoch). */
  arrived: Record<string, number>;
  /** Replace the queue with a REST snapshot taken from `since` on; keeps live arrivals after it. */
  seed: (pending: Approval[], since?: number) => void;
  requested: (approval: Approval) => void;
  resolve: (approval: Approval) => void;
  defer: (id: string) => void;
  reset: () => void;
};

const byCreated = (a: Approval, b: Approval) => Date.parse(a.created_at) - Date.parse(b.created_at);
const RESOLVED_KEPT = 20;

export const useApprovals = create<Approvals>((set) => ({
  pending: [],
  resolved: [],
  deferred: [],
  arrived: {},
  seed: (snapshot, since = 0) =>
    set((state) => {
      const live = state.pending.filter(
        (a) => (state.arrived[a.id] ?? 0) >= since && !snapshot.some((s) => s.id === a.id),
      );
      const pending = [...snapshot.filter((a) => a.status === "pending"), ...live].sort(byCreated);
      return {
        pending,
        deferred: state.deferred.filter((id) => pending.some((a) => a.id === id)),
      };
    }),
  requested: (approval) =>
    set((state) =>
      approval.status !== "pending" || state.resolved.some((a) => a.id === approval.id)
        ? state
        : {
            pending: [...state.pending.filter((a) => a.id !== approval.id), approval].sort(
              byCreated,
            ),
            arrived: { ...state.arrived, [approval.id]: Date.now() },
          },
    ),
  resolve: (approval) =>
    set((state) => ({
      pending: state.pending.filter((a) => a.id !== approval.id),
      deferred: state.deferred.filter((id) => id !== approval.id),
      resolved: [approval, ...state.resolved.filter((a) => a.id !== approval.id)].slice(
        0,
        RESOLVED_KEPT,
      ),
    })),
  defer: (id) => set((state) => ({ deferred: [...new Set([...state.deferred, id])] })),
  reset: () => set({ pending: [], resolved: [], deferred: [], arrived: {} }),
}));

/** The approval the global modal should show, if any. */
export function nextForModal(state: Pick<Approvals, "pending" | "deferred">): Approval | null {
  return state.pending.find((a) => !state.deferred.includes(a.id)) ?? null;
}
