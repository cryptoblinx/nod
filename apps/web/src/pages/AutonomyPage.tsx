import { useState } from "react";
import { type Autonomy, POSTPONE_DAYS, useAutonomy, useDemote, useFreeze, usePostpone, usePromote } from "../api/autonomy";
import { formatDateTime } from "../lib/format";

const ACTION_LABELS: Record<string, string> = {
  send_email: "Send email",
  classify_reply: "Classify reply",
  reply_email: "Reply to email",
};
/** Why a level changed, in words. The code itself stays on screen next to it. */
const CAUSE_LABELS: Record<string, string> = {
  owner_corrected_auto: "The owner corrected an automatic email",
  owner_discarded_auto: "The owner discarded an automatic email",
  owner_corrected_auto_reply: "The owner corrected an automatic reply",
  owner_discarded_auto_reply: "The owner discarded an automatic reply",
  bounces_over_3: "More than 3 bounces",
  spam_complaint: "A spam complaint",
  suppressed_unsubscribed: "An opt-out from a suppressed address",
  send_errors: "Repeated send errors",
  mailbox_paused: "A mailbox was paused",
  manual: "Changed by hand",
  repair: "Repaired by the system",
};
const LEVEL_LABELS: Record<string, string> = { with_approval: "With approval", autonomous: "Autonomous" };

type Confirming = "promote" | "postpone" | "demote" | "freeze" | null;

const PROMOTE_TEXT =
  "The agent will approve and schedule emails on its own within the limits. You will read a daily summary and a sample of 5.";
const DEMOTE_AUTONOMOUS_TEXT = "Emails approved automatically and not yet sent go back to review; the counter restarts.";
const DEMOTE_APPROVAL_TEXT = "The counter of approvals without correction restarts.";

function confirmText(confirming: Exclude<Confirming, null>, row: Autonomy, label: string): string {
  if (confirming === "promote") return `Promote ${label} to autonomous? ${PROMOTE_TEXT}`;
  if (confirming === "postpone") {
    return `Postpone the proposal for ${label}? It stays quiet for ${POSTPONE_DAYS} days; you can still promote it any time.`;
  }
  if (confirming === "demote") {
    return `Demote ${label}? ${row.level === "autonomous" ? DEMOTE_AUTONOMOUS_TEXT : DEMOTE_APPROVAL_TEXT}`;
  }
  return `${row.frozen ? "Unfreeze" : "Freeze"} ${label}?`;
}

const DAY_MS = 24 * 60 * 60 * 1000;

/** What the Proposal row says: proposed, postponed until a date, or nothing yet. */
function proposalText(row: Autonomy): string {
  const postponed = Boolean(row.proposal_snoozed_at) && !row.proposed_at;
  if (row.proposal && !postponed) return "Proposed, ready to promote";
  if (row.proposal_snoozed_at) {
    const until = new Date(new Date(row.proposal_snoozed_at).getTime() + POSTPONE_DAYS * DAY_MS);
    return `Postponed until ${formatDateTime(until.toISOString())}`;
  }
  return "None yet";
}

function AutonomyBlock({ row }: { row: Autonomy }) {
  const promote = usePromote();
  const postpone = usePostpone();
  const demote = useDemote();
  const freeze = useFreeze();
  const [confirming, setConfirming] = useState<Confirming>(null);
  const label = ACTION_LABELS[row.action] ?? row.action;
  const freezeVerb = row.frozen ? "unfreeze" : "freeze";
  const pending = promote.isPending || postpone.isPending || demote.isPending || freeze.isPending;
  const error = (promote.error ?? postpone.error ?? demote.error ?? freeze.error)?.message ?? null;

  function ask(next: Exclude<Confirming, null>) {
    promote.reset();
    postpone.reset();
    demote.reset();
    freeze.reset();
    setConfirming(next);
  }

  function confirm() {
    const done = { onSuccess: () => setConfirming(null) };
    if (confirming === "promote") promote.mutate({ action: row.action }, done);
    if (confirming === "postpone") postpone.mutate({ action: row.action }, done);
    if (confirming === "demote") demote.mutate({ action: row.action }, done);
    if (confirming === "freeze") freeze.mutate({ action: row.action, frozen: !row.frozen }, done);
  }

  return (
    <section className="panel autonomy-block" aria-labelledby={`autonomy-${row.action}`}>
      <h2 id={`autonomy-${row.action}`} className="panel-title">
        {label}
      </h2>
      <dl className="facts">
        <dt>Level</dt>
        <dd>{LEVEL_LABELS[row.level] ?? row.level}</dd>
        <dt>Approvals</dt>
        <dd>
          {row.clean_approvals} of {row.needed} approved without correction
        </dd>
        <dt>Proposal</dt>
        <dd>{proposalText(row)}</dd>
        <dt>Freeze</dt>
        <dd>{row.frozen ? "Frozen" : "Not frozen"}</dd>
      </dl>
      {error && (
        <p role="alert" className="alert alert-danger">
          {error}
        </p>
      )}
      {confirming ? (
        <div className="row" role="group" aria-label={`Confirm ${confirming}`}>
          <p>
            {confirmText(confirming, row, label)}
          </p>
          <button className="btn btn-danger" type="button" disabled={pending} onClick={confirm}>
            Confirm {confirming === "freeze" ? freezeVerb : confirming}
          </button>
          <button className="btn btn-quiet" type="button" onClick={() => setConfirming(null)}>
            Cancel
          </button>
        </div>
      ) : (
        <div className="row">
          {row.proposal && (
            <button
              className="btn btn-primary"
              type="button"
              onClick={() => ask("promote")}
            >
              Promote to autonomous
            </button>
          )}
          {row.proposed_at && (
            <button className="btn" type="button" onClick={() => ask("postpone")}>
              Postpone
            </button>
          )}
          <button className="btn" type="button" onClick={() => ask("demote")}>
            Demote
          </button>
          <button className="btn" type="button" onClick={() => ask("freeze")}>
            {row.frozen ? "Unfreeze" : "Freeze"}
          </button>
        </div>
      )}
      {row.history.length > 0 && (
        <>
          <h3 className="card-label">History</h3>
          <ol className="history">
            {row.history.map((change) => (
              <li key={`${change.since}-${change.level}`}>
                {formatDateTime(change.since)}: {LEVEL_LABELS[change.level] ?? change.level} (
                <span className="mono">{change.change_reason}</span>
                {CAUSE_LABELS[change.change_reason] && `: ${CAUSE_LABELS[change.change_reason]}`}) by {change.changed_by}
              </li>
            ))}
          </ol>
        </>
      )}
    </section>
  );
}

export function AutonomyPage() {
  const autonomy = useAutonomy();
  return (
    <section aria-labelledby="autonomy-title" className="stack">
      <h1 id="autonomy-title" className="page-title">
        Autonomy
      </h1>
      <p className="page-status">
        Each action starts with your approval. After enough clean approvals the system proposes working alone; only you promote it.
      </p>
      {autonomy.isPending && <p className="page-status">Loading…</p>}
      {autonomy.isError && (
        <p role="alert" className="alert alert-danger">
          {autonomy.error.message}
        </p>
      )}
      {autonomy.data?.map((row) => <AutonomyBlock key={row.action} row={row} />)}
    </section>
  );
}
