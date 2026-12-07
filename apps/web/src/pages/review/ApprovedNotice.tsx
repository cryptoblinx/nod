import { useEffect } from "react";
import { useUnapprove } from "../../api/messages";
import type { ReviewItem } from "../../api/review";
import { formatDateTime } from "../../lib/format";
import { ErrorAlert } from "../fields";

/** How long the Undo stays on screen after an approval. Later, Messages can still send it back. */
export const UNDO_MS = 10_000;

type Props = { item: ReviewItem; onClose: () => void };

/**
 * The email just approved, with Undo for a few seconds: approving moves on to the next card, so a
 * second press of A must never be the last word on an email nobody read.
 */
export function ApprovedNotice({ item, onClose }: Props) {
  const unapprove = useUnapprove();
  const pending = unapprove.isPending;
  const failed = unapprove.isError;

  useEffect(() => {
    // An undo in flight or failed keeps the notice up, so its outcome stays visible.
    if (pending || failed) return;
    const timer = setTimeout(onClose, UNDO_MS);
    return () => clearTimeout(timer);
  }, [item.id, pending, failed, onClose]);

  const when = item.scheduled_for ? `, leaves ${formatDateTime(item.scheduled_for)}` : "";
  return (
    <div role="status" aria-label="Approved" className="alert alert-warn row">
      <p>
        Approved #{item.id} {item.company ?? "Unknown company"}
        {when}.
      </p>
      <button
        className="btn"
        type="button"
        disabled={pending}
        onClick={() => unapprove.mutate(item.id, { onSuccess: onClose })}
      >
        Undo
      </button>
      {failed && (
        // A failed undo keeps the notice up so the reason can be read; this closes it.
        <button className="btn btn-quiet" type="button" onClick={onClose}>
          Close
        </button>
      )}
      <ErrorAlert error={unapprove.error} />
    </div>
  );
}
