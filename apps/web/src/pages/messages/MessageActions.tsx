import { useState } from "react";
import { type MessageRow, useCancelMessage, useUnapprove } from "../../api/messages";
import { ConfirmGroup } from "../ConfirmGroup";
import { ErrorAlert } from "../fields";

/** States in which an email has not been taken by the sender yet. */
const WAITING_TO_LEAVE = new Set(["approved", "scheduled"]);
const CANCELLABLE = new Set(["draft", "in_review", "approved", "scheduled"]);

export const CANCEL_TEXT = "Cancel this email? It will not be sent, and it stays in the list as discarded.";
export const BACK_TEXT = "Send this email back to Review? It will not leave until you approve it again.";

type Asking = "cancel" | "back" | null;

/** Back to Review (only the owner's own approvals) and Cancel, each asking once before it acts. */
export function MessageActions({ row }: { row: MessageRow }) {
  const unapprove = useUnapprove();
  const cancel = useCancelMessage();
  const [asking, setAsking] = useState<Asking>(null);
  const canGoBack = WAITING_TO_LEAVE.has(row.status) && row.approved_by === "owner";
  const canCancel = CANCELLABLE.has(row.status);
  if (!canGoBack && !canCancel) return null;

  const busy = unapprove.isPending || cancel.isPending;
  // Success or refusal, the question closes; a refusal then shows under the buttons.
  const done = { onSettled: () => setAsking(null) };

  if (asking === "cancel") {
    return (
      <ConfirmGroup
        label={`Confirm cancel of email ${row.id}`}
        text={CANCEL_TEXT}
        confirmLabel="Yes, cancel it"
        busy={busy}
        onConfirm={() => cancel.mutate(row.id, done)}
        onCancel={() => setAsking(null)}
      />
    );
  }
  if (asking === "back") {
    return (
      <ConfirmGroup
        label={`Confirm back to review of email ${row.id}`}
        text={BACK_TEXT}
        confirmLabel="Yes, back to Review"
        busy={busy}
        onConfirm={() => unapprove.mutate(row.id, done)}
        onCancel={() => setAsking(null)}
      />
    );
  }
  return (
    <div className="stack-form">
      <div className="row">
        {canGoBack && (
          <button
            className="btn"
            type="button"
            aria-label={`Back to Review: email ${row.id}`}
            onClick={() => {
              unapprove.reset();
              setAsking("back");
            }}
          >
            Back to Review
          </button>
        )}
        {canCancel && (
          <button
            className="btn btn-quiet"
            type="button"
            aria-label={`Cancel email ${row.id}`}
            onClick={() => {
              cancel.reset();
              setAsking("cancel");
            }}
          >
            Cancel
          </button>
        )}
      </div>
      <ErrorAlert error={unapprove.error ?? cancel.error} />
    </div>
  );
}
