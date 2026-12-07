import { useState } from "react";
import { type Mailbox, useMailboxes, useResumeMailbox } from "../api/mailboxes";
import { formatDateTime } from "../lib/format";
import { ErrorAlert } from "./fields";
import { LimitsForm } from "./mailboxes/LimitsForm";
import { LiveChecklist } from "./mailboxes/LiveChecklist";
import { MailboxForm } from "./mailboxes/MailboxForm";
import { ModeControl } from "./mailboxes/ModeControl";
import { UncertainSends } from "./mailboxes/UncertainSends";

const READING_LABELS: Record<string, string> = {
  ok: "Reading",
  paused: "Paused",
  error: "Error",
  not_connected: "Not connected",
};
const SENDING_LABELS: Record<string, string> = { ok: "Ready", paused: "Paused", error: "Error" };

/** What each mode means for the mail, in words: the mode decides whether anything really leaves. */
export const MODE_TEXT: Record<string, string> = {
  disabled: "Disabled: nothing is sent and no drafts are written for this mailbox.",
  dry_run: "Dry run: emails are marked sent but go to a folder on the server. Nothing reaches anyone.",
  live: "Live: real mail goes out.",
};

/** Sending is only "Ready" when the mode lets mail out; otherwise the mode is the answer. */
function sendingText(mailbox: Mailbox): string {
  const health = SENDING_LABELS[mailbox.status.send_status] ?? mailbox.status.send_status;
  if (mailbox.status.send_status !== "ok") return health;
  if (mailbox.send_mode === "disabled") return "Off (mode Disabled)";
  if (mailbox.send_mode === "dry_run") return "Ready, dry run only";
  return health;
}

function changeText(mailbox: Mailbox): string | null {
  const change = mailbox.mode_changed;
  if (!change) return null;
  return `Changed by ${change.actor} on ${formatDateTime(change.at)}, from ${change.from_mode ?? "?"} to ${change.to_mode ?? "?"}.`;
}

export const RESUME_TEXT =
  "Mail due from this mailbox goes out again, inside each recipient's window. The send level stays where it is.";

function ResumeSending({ mailbox }: { mailbox: Mailbox }) {
  const resume = useResumeMailbox();
  const [confirming, setConfirming] = useState(false);
  function confirm() {
    resume.mutate(mailbox.id, { onSuccess: () => setConfirming(false) });
  }
  return (
    <div className="stack-form">
      {confirming ? (
        <div className="row" role="group" aria-label="Confirm resume">
          <p>
            Resume sending from {mailbox.address}? {RESUME_TEXT}
          </p>
          <button className="btn btn-primary" type="button" disabled={resume.isPending} onClick={confirm}>
            Confirm resume
          </button>
          <button className="btn btn-quiet" type="button" onClick={() => setConfirming(false)}>
            Cancel
          </button>
        </div>
      ) : (
        <div className="row">
          <button className="btn" type="button" onClick={() => setConfirming(true)}>
            Resume sending
          </button>
        </div>
      )}
      <ErrorAlert error={resume.error} />
    </div>
  );
}

function MailboxBlock({ mailbox }: { mailbox: Mailbox }) {
  const { status } = mailbox;
  const headingId = `mailbox-${mailbox.id}`;
  return (
    <section className="panel" aria-labelledby={headingId}>
      <h3 id={headingId} className="panel-title mono">
        {mailbox.address}
      </h3>
      <dl className="facts">
        <dt>Name</dt>
        <dd>{mailbox.display_name}</dd>
        <dt>Reading</dt>
        <dd>{READING_LABELS[status.read_status] ?? status.read_status}</dd>
        <dt>Mode</dt>
        <dd>
          <strong>{MODE_TEXT[mailbox.send_mode] ?? mailbox.send_mode}</strong>
          {changeText(mailbox) && <span className="cell-sub">{changeText(mailbox)}</span>}
        </dd>
        <dt>Sending</dt>
        <dd>{sendingText(mailbox)}</dd>
        <dt>Sent today</dt>
        <dd>
          {status.sent_today} of {status.cap_today}
        </dd>
        <dt>Ramp</dt>
        <dd>{status.ramping ? "Ramping up" : "Full limit"}</dd>
        {status.pause_reason && (
          <>
            <dt>Pause reason</dt>
            <dd>{status.pause_reason}</dd>
          </>
        )}
        <dt>Limits</dt>
        <dd>
          {mailbox.daily_limit} a day, {mailbox.spacing_minutes} min apart
        </dd>
        <dt>Provider</dt>
        <dd>
          {mailbox.provider}, {mailbox.timezone}
        </dd>
        <dt>Last read</dt>
        <dd>{mailbox.last_read_at ? formatDateTime(mailbox.last_read_at) : "never"}</dd>
        <dt>Sent folder</dt>
        <dd>{mailbox.reads_sent_folder ? "Read" : "Not read"}</dd>
      </dl>
      <UncertainSends mailboxId={mailbox.id} />
      {status.send_status !== "ok" && <ResumeSending mailbox={mailbox} />}
      <LimitsForm mailbox={mailbox} />
      <LiveChecklist mailboxId={mailbox.id} />
      <ModeControl mailbox={mailbox} />
    </section>
  );
}

export function MailboxesPage() {
  const mailboxes = useMailboxes();
  return (
    <section aria-labelledby="mailboxes-title" className="stack">
      <h1 id="mailboxes-title" className="page-title">
        Mailboxes
      </h1>
      <p className="page-status">
        Nothing leaves the system until a mailbox is live, and live waits for the gate (G1-G6) or, before it, goes only to the test addresses.
      </p>
      {mailboxes.isPending && <p className="page-status">Loading…</p>}
      <ErrorAlert error={mailboxes.error} />
      {mailboxes.data?.length === 0 && <p className="page-status">No mailboxes yet.</p>}
      {mailboxes.data?.map((mailbox) => <MailboxBlock key={mailbox.id} mailbox={mailbox} />)}
      <section className="panel" aria-labelledby="new-mailbox-title">
        <h2 id="new-mailbox-title" className="panel-title">
          Add mailbox
        </h2>
        <MailboxForm />
      </section>
    </section>
  );
}
