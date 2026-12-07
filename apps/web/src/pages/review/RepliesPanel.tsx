import { useId } from "react";
import { type Reply, useAttended, useUnattendedReplies } from "../../api/review";
import { formatDateTime } from "../../lib/format";
import { ErrorAlert } from "../fields";

function ReplyRow({ reply }: { reply: Reply }) {
  const attended = useAttended();
  const company = reply.company ?? "Unknown company";
  return (
    <li aria-label={`${company}, ${reply.contact_name ?? "unknown contact"}`} className="reply-row stack-form">
      <p className="message-meta">
        <strong>{company}</strong>
        {reply.contact_name && <span>{reply.contact_name}</span>}
        <span className="badge badge-quiet">{reply.classification ?? "Unclassified"}</span>
        <span className="meta-label">Received {formatDateTime(reply.received_at)}</span>
      </p>
      <p className="reply-text">{reply.body}</p>
      <div className="row">
        {/* One click on purpose: it only records that the owner dealt with the reply himself. */}
        <button className="btn" type="button" disabled={attended.isPending} onClick={() => attended.mutate(reply.id)}>
          Attended
        </button>
      </div>
      <ErrorAlert error={attended.error} />
    </li>
  );
}

/**
 * Replies nobody has dealt with yet. Rendered only while there are some (or the list failed),
 * so a quiet day leaves the review page as it was.
 */
export function RepliesPanel() {
  const titleId = useId();
  const replies = useUnattendedReplies();
  if (replies.isError) return <ErrorAlert error={replies.error} />;
  if (!replies.data || replies.data.length === 0) return null;
  return (
    <section aria-labelledby={titleId} className="panel stack-form">
      <h2 id={titleId} className="panel-title">
        Replies waiting
      </h2>
      <p className="panel-note">
        Prospects who wrote back. Mark one attended once you have dealt with it yourself, and the agent leaves that thread alone.
      </p>
      <ul className="plain-list">
        {replies.data.map((reply) => (
          <ReplyRow key={reply.id} reply={reply} />
        ))}
      </ul>
    </section>
  );
}
