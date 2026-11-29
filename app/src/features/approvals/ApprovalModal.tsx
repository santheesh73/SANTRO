import * as Dialog from "@radix-ui/react-dialog";
import { useLocation } from "react-router";
import { nextForModal, useApprovals } from "../../stores/approvals";
import { ApprovalCard } from "./ApprovalCard";

/** Pops up on any page when an approval is waiting (except the Approvals page, which lists them). */
export function ApprovalModal() {
  const location = useLocation();
  const approval = useApprovals(nextForModal);
  const waiting = useApprovals((state) => state.pending.length);
  const defer = useApprovals((state) => state.defer);
  const open = approval !== null && location.pathname !== "/approvals";

  return (
    <Dialog.Root open={open} onOpenChange={(next) => !next && approval && defer(approval.id)}>
      <Dialog.Portal>
        <Dialog.Overlay className="dialog-overlay" />
        <Dialog.Content className="dialog-content approval-dialog" role="alertdialog">
          <Dialog.Title className="sr-only">Approval needed</Dialog.Title>
          <Dialog.Description className="sr-only">
            Santro is waiting for you to approve or deny an action.
          </Dialog.Description>
          {waiting > 1 && <p className="approval-queue">1 of {waiting} waiting</p>}
          {approval && (
            <ApprovalCard
              key={approval.id}
              approval={approval}
              extraActions={
                <button type="button" className="text-button" onClick={() => defer(approval.id)}>
                  Review later
                </button>
              }
            />
          )}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
