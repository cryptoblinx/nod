import { type FormEvent, useEffect, useId, useRef, useState } from "react";
import { IN_REVIEW, type ReviewItem } from "../../api/review";
import { formatDateTime } from "../../lib/format";
import { TextAreaField } from "../fields";

const SUBJECT_MAX_LENGTH = 200;
const BODY_MAX_LENGTH = 5000;
const NOTE_MAX_LENGTH = 1000;
const FIRST_STEP = 1;
const REPLY_TYPE = "reply";
const REDO_NOTE_HINT = "Kept as a standing note for this playbook.";
const DISCARD_NOTE_HINT = "Kept for this playbook; reject notes start inactive (switch it on in Lessons).";

export type Draft = { subject: string; body: string };
export type Panel = "redo" | "discard" | null;

/** Everything a card can ask for; the page owns the state, so keys and buttons share one path. */
export type CardActions = {
  focus: (item: ReviewItem) => void;
  changeDraft: (item: ReviewItem, draft: Draft) => void;
  approve: (item: ReviewItem) => void;
  save: (item: ReviewItem) => void;
  openRedo: (item: ReviewItem) => void;
  submitRedo: (item: ReviewItem, note: string) => void;
  openDiscard: (item: ReviewItem) => void;
  changeDiscardNote: (note: string) => void;
  confirmDiscard: (item: ReviewItem) => void;
  closePanel: () => void;
};

type Props = {
  item: ReviewItem;
  draft: Draft;
  dirty: boolean;
  active: boolean;
  busy: boolean;
  error: string | undefined;
  panel: Panel;
  /** The optional note of the open discard; the page keeps it so Enter confirms with it. */
  discardNote: string;
  actions: CardActions;
};

const STATE_LABELS: Record<string, string> = {
  approved: "Approved",
  scheduled: "Scheduled",
  sending: "Sending",
  sent: "Sent",
};

/** Mounted only by R or the Redo button, so taking focus on mount answers that request. */
function RedoForm({ onSubmit, onCancel, busy }: { onSubmit: (note: string) => void; onCancel: () => void; busy: boolean }) {
  const noteId = useId();
  const noteRef = useRef<HTMLInputElement>(null);
  const [note, setNote] = useState("");
  useEffect(() => {
    noteRef.current?.focus();
  }, []);
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (note.trim()) onSubmit(note.trim());
  }
  return (
    <form className="note-form" onSubmit={submit}>
      <label htmlFor={noteId}>Note for the rewrite</label>
      <input
        ref={noteRef}
        id={noteId}
        value={note}
        maxLength={NOTE_MAX_LENGTH}
        onChange={(event) => setNote(event.target.value)}
      />
      <p className="panel-note">{REDO_NOTE_HINT}</p>
      <div className="row">
        <button className="btn btn-primary" type="submit" disabled={busy || !note.trim()}>
          Send back
        </button>
        <button className="btn btn-quiet" type="button" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

/** Mounted by D or the Discard button; focus goes to Confirm so the Enter it promises really confirms. */
type DiscardProps = {
  busy: boolean;
  note: string;
  onNote: (note: string) => void;
  onConfirm: () => void;
  onKeep: () => void;
};

function DiscardConfirm({ busy, note, onNote, onConfirm, onKeep }: DiscardProps) {
  const confirmRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    confirmRef.current?.focus();
  }, []);
  return (
    <div className="note-form" role="group" aria-label="Confirm discard">
      <p>Discard this email? Press Enter to confirm or Esc to keep it.</p>
      <TextAreaField
        label="Note (optional)"
        rows={2}
        value={note}
        maxLength={NOTE_MAX_LENGTH}
        onChange={(event) => onNote(event.target.value)}
      />
      <p className="panel-note">{DISCARD_NOTE_HINT}</p>
      <div className="row">
        <button ref={confirmRef} className="btn btn-danger" type="button" data-confirm disabled={busy} onClick={onConfirm}>
          Confirm discard
        </button>
        <button className="btn btn-quiet" type="button" onClick={onKeep}>
          Keep
        </button>
      </div>
    </div>
  );
}

function Issues({ label, entries, tone }: { label: string; entries: string[]; tone: "danger" | "warn" }) {
  if (entries.length === 0) return null;
  return (
    <ul aria-label={label} className={`issues alert alert-${tone}`}>
      {entries.map((entry) => (
        <li key={entry}>{entry}</li>
      ))}
    </ul>
  );
}

function Signal({ item }: { item: ReviewItem }) {
  if (!item.signal_title) return <p className="message-meta">No signal attached.</p>;
  return (
    <p className="message-meta">
      <span className="meta-label">Hook</span>{" "}
      {item.signal_url ? (
        <a href={item.signal_url} target="_blank" rel="noreferrer">
          {item.signal_title}
        </a>
      ) : (
        item.signal_title
      )}
    </p>
  );
}

function statusLine(item: ReviewItem): string | null {
  if (item.status === IN_REVIEW) return null;
  const who = item.approved_by === "auto" ? "Auto-approved" : STATE_LABELS[item.status] ?? item.status;
  return item.scheduled_for ? `${who}, scheduled ${formatDateTime(item.scheduled_for)}` : who;
}

export function MessageCard({ item, draft, dirty, active, busy, error, panel, discardNote, actions }: Props) {
  const titleId = useId();
  const reviewable = item.status === IN_REVIEW;
  const isReply = item.kind === REPLY_TYPE;
  const status = statusLine(item);
  const contact = [item.contact_name, item.contact_job_title, item.email].filter(Boolean).join(", ");
  return (
    <article
      className="message-card"
      data-card-id={item.id}
      data-active={active || undefined}
      aria-labelledby={titleId}
      tabIndex={-1}
      onFocus={() => actions.focus(item)}
    >
      <header className="message-head">
        <h2 id={titleId} className="panel-title">
          {item.company ?? "Unknown company"}
        </h2>
        <span className="mono message-ref">
          #{item.id}
          {item.campaign && ` · ${item.campaign}`}
        </span>
        {isReply ? (
          <span className="badge badge-warn">Reply</span>
        ) : (
          <span className="badge badge-quiet">{item.step_number === FIRST_STEP ? "First email" : "Follow-up"}</span>
        )}
        {item.corrected && <span className="badge badge-warn">Corrected</span>}
        {item.expires_on && <span className="message-due">Due {item.expires_on}</span>}
      </header>
      {status && <p className="message-status">{status}</p>}
      <Signal item={item} />
      <p className="message-meta">
        <span className="meta-label">Contact</span> {contact || "No contact"}
        {item.contact_source && (
          <>
            {" "}
            <span className="meta-label">Source</span> {item.contact_source}
          </>
        )}
      </p>
      <Issues label="Problems" entries={item.problems} tone="danger" />
      <Issues label="Warnings" entries={item.warnings} tone="warn" />
      {isReply && item.thread_text && (
        <figure className="thread-quote">
          <figcaption className="meta-label">Their message</figcaption>
          <blockquote>{item.thread_text}</blockquote>
        </figure>
      )}
      <label className="field">
        <span>Subject</span>
        <input
          value={draft.subject}
          maxLength={SUBJECT_MAX_LENGTH}
          onChange={(event) => actions.changeDraft(item, { ...draft, subject: event.target.value })}
        />
      </label>
      <label className="field">
        <span>Body</span>
        <textarea
          rows={9}
          value={draft.body}
          maxLength={BODY_MAX_LENGTH}
          onChange={(event) => actions.changeDraft(item, { ...draft, body: event.target.value })}
        />
      </label>
      <div className="message-footer">
        <span className="meta-label">
          {isReply ? "Signature, added automatically (read-only)" : "Footer, added automatically (read-only)"}
        </span>
        <p className="mono">{item.footer_text}</p>
      </div>
      {error && (
        <p role="alert" className="alert alert-danger">
          {error}
        </p>
      )}
      {item.approved_by === "auto" && (
        <p className="panel-note">Correcting or discarding an auto-approved email sends sending back to approval.</p>
      )}
      <div className="row message-actions">
        {reviewable && (
          <button
            className="btn btn-primary"
            type="button"
            aria-keyshortcuts="a"
            disabled={busy}
            onClick={() => actions.approve(item)}
          >
            Approve
          </button>
        )}
        <button className="btn" type="button" disabled={busy || !dirty} onClick={() => actions.save(item)}>
          Save
        </button>
        <button
          className="btn"
          type="button"
          aria-keyshortcuts="r"
          aria-expanded={panel === "redo"}
          disabled={busy}
          onClick={() => actions.openRedo(item)}
        >
          Redo
        </button>
        <button
          className="btn btn-quiet"
          type="button"
          aria-keyshortcuts="d"
          aria-expanded={panel === "discard"}
          disabled={busy}
          onClick={() => actions.openDiscard(item)}
        >
          Discard
        </button>
      </div>
      {panel === "redo" && (
        <RedoForm busy={busy} onSubmit={(note) => actions.submitRedo(item, note)} onCancel={actions.closePanel} />
      )}
      {panel === "discard" && (
        <DiscardConfirm
          busy={busy}
          note={discardNote}
          onNote={actions.changeDiscardNote}
          onConfirm={() => actions.confirmDiscard(item)}
          onKeep={actions.closePanel}
        />
      )}
    </article>
  );
}
