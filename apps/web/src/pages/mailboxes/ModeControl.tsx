import { useId, useState } from "react";
import { type Mailbox, type SendMode, useSetMailboxMode } from "../../api/mailboxes";
import { ErrorAlert, SelectField } from "../fields";

export const LIVE_NOTE_TEXT =
  "Live sends real mail. The server refuses it until G1-G6 are done (or NOD_TEST_RECIPIENTS lists your test addresses), a sending provider is configured and the unsubscribe address is on the public host.";
export const LIVE_CONFIRM_TEXT =
  "Real mail goes out to the recipients of every approved message that is due, inside their windows.";
/** What each change does, said before it happens: a stray key on the select must not change a mailbox. */
export const CONFIRM_TEXT: Record<SendMode, string> = {
  disabled: "Nothing will be sent from it, and no new drafts are written for it.",
  dry_run: "Emails will be marked sent but go to a folder on the server. Nothing reaches anyone.",
  live: LIVE_CONFIRM_TEXT,
};
const MODE_NAMES: Record<SendMode, string> = { disabled: "Disabled", dry_run: "Dry run", live: "Live" };

const MODES: SendMode[] = ["disabled", "dry_run", "live"];
const isMode = (value: string): value is SendMode => MODES.includes(value as SendMode);

/**
 * The send mode of one mailbox. Every change asks first and only then reaches the server; the
 * server's refusal of live (gate, test list, provider, public link) is shown as it is.
 */
export function ModeControl({ mailbox }: { mailbox: Mailbox }) {
  const setMode = useSetMailboxMode();
  const noteId = useId();
  const [asking, setAsking] = useState<SendMode | null>(null);

  function change(value: string) {
    if (!isMode(value) || value === mailbox.send_mode) return;
    setMode.reset();
    setAsking(value);
  }

  function confirm() {
    if (!asking) return;
    setMode.mutate({ id: mailbox.id, mode: asking }, { onSettled: () => setAsking(null) });
  }

  return (
    <div className="stack-form">
      <SelectField
        label="Mode"
        value={asking ?? mailbox.send_mode}
        aria-describedby={noteId}
        disabled={setMode.isPending || asking !== null}
        onChange={(event) => change(event.target.value)}
      >
        <option value="disabled">Disabled</option>
        <option value="dry_run">Dry run</option>
        <option value="live">Live</option>
      </SelectField>
      <p id={noteId} className="panel-note">
        {LIVE_NOTE_TEXT}
      </p>
      {asking && (
        <div className="row" role="group" aria-label={asking === "live" ? "Confirm live sending" : `Confirm ${MODE_NAMES[asking]}`}>
          <p>
            {asking === "live"
              ? `Send real mail from ${mailbox.address}? `
              : `Change ${mailbox.address} to ${MODE_NAMES[asking]}? `}
            {CONFIRM_TEXT[asking]}
          </p>
          <button className="btn btn-primary" type="button" disabled={setMode.isPending} onClick={confirm}>
            Confirm {MODE_NAMES[asking].toLowerCase()}
          </button>
          <button className="btn btn-quiet" type="button" onClick={() => setAsking(null)}>
            Cancel
          </button>
        </div>
      )}
      <ErrorAlert error={setMode.error} />
    </div>
  );
}
