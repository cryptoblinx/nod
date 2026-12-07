import { useId, useState } from "react";
import { type SettleKind, type UncertainMessage, useSettleUncertain, useUncertain } from "../../api/mailboxes";
import { formatDateTime } from "../../lib/format";
import { ConfirmGroup } from "../ConfirmGroup";
import { ErrorAlert } from "../fields";

const CHOICES: Record<SettleKind, { button: string; group: string; yes: string; text: string }> = {
  "confirm-sent": {
    button: "Confirm sent",
    group: "Confirm marking as sent",
    yes: "Yes, it was sent",
    text: "Use this when the email is in the Sent folder. It marks it sent and advances the lead.",
  },
  "not-sent": {
    button: "Not sent",
    group: "Confirm marking as not sent",
    yes: "Yes, it was not sent",
    text: "Use this when the email never left. It returns it to the review queue, and today's slot is given back.",
  },
};

function UncertainRow({ message }: { message: UncertainMessage }) {
  const settle = useSettleUncertain();
  const [asking, setAsking] = useState<SettleKind | null>(null);
  const who = [message.contact_name, message.company].filter(Boolean).join(", ");
  const choice = asking ? CHOICES[asking] : null;
  return (
    <li aria-label={message.subject} className="stack-form">
      <p>
        <span className="mono">{message.subject}</span>
        {message.kind === "reply" && <span className="badge badge-quiet">Reply</span>}
      </p>
      <p className="panel-note">
        {who || "Unknown contact"}
        {message.scheduled_for && `, scheduled ${formatDateTime(message.scheduled_for)}`}
      </p>
      {asking && choice ? (
        <ConfirmGroup
          label={choice.group}
          text={choice.text}
          confirmLabel={choice.yes}
          busy={settle.isPending}
          onConfirm={() => settle.mutate({ id: message.id, kind: asking })}
          onCancel={() => setAsking(null)}
        />
      ) : (
        <div className="row">
          {(Object.keys(CHOICES) as SettleKind[]).map((kind) => (
            <button
              key={kind}
              className="btn"
              type="button"
              onClick={() => {
                settle.reset();
                setAsking(kind);
              }}
            >
              {CHOICES[kind].button}
            </button>
          ))}
        </div>
      )}
      <ErrorAlert error={settle.error} />
    </li>
  );
}

/** Mail whose send ended without an answer from the provider. Shown only while there is something to decide. */
export function UncertainSends({ mailboxId }: { mailboxId: number }) {
  const titleId = useId();
  const uncertain = useUncertain(mailboxId);
  if (uncertain.isError) return <ErrorAlert error={uncertain.error} />;
  if (!uncertain.data || uncertain.data.length === 0) return null;
  return (
    <section aria-labelledby={titleId} className="stack-form">
      <h4 id={titleId} className="card-label">
        Uncertain sends
      </h4>
      <p className="panel-note">
        These emails may or may not have left. Look in the mailbox's Sent folder, then say which it was.
      </p>
      <ul className="plain-list">
        {uncertain.data.map((message) => (
          <UncertainRow key={message.id} message={message} />
        ))}
      </ul>
    </section>
  );
}
