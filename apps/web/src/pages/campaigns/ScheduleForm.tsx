import { type FormEvent, useState } from "react";
import { type Campaign, type CampaignIdentity, useDeleteCampaign, useUpdateSchedule } from "../../api/campaigns";
import type { Mailbox } from "../../api/mailboxes";
import { ErrorAlert, SelectField, TextAreaField, TextField } from "../fields";
import { OFFER_HINT, OFFER_MAX, PROOF_HINT, PROOF_MAX } from "./offerText";
import { WEEKDAYS } from "./weekdays";

const clock = (time: string) => time.slice(0, 5);

type EditProps = {
  campaign: Campaign;
  mailboxes: Mailbox[];
  /** True once the campaign has emails that were not discarded: who sends and how is then fixed. */
  hasEmails: boolean;
  onDone: () => void;
};

const LOCKED_NOTE =
  "This campaign already has emails, so its mailbox, language, signature, target role and segment stay as they are. Discard its emails first, or create a new campaign.";

/** Everything of a campaign that already exists; who sends and how only while it has no emails. */
export function CampaignEditForm({ campaign, mailboxes, hasEmails, onDone }: EditProps) {
  const update = useUpdateSchedule(campaign.id);
  const [start, setStart] = useState(clock(campaign.window_start));
  const [end, setEnd] = useState(clock(campaign.window_end));
  const [days, setDays] = useState<number[]>(campaign.weekdays);
  const [zone, setZone] = useState(campaign.default_timezone);
  const [limit, setLimit] = useState(String(campaign.daily_limit));
  const [mailboxId, setMailboxId] = useState(String(campaign.mailbox_id));
  const [segment, setSegment] = useState(campaign.segment ?? "");
  const [role, setRole] = useState(campaign.target_title ?? "");
  const [signature, setSignature] = useState(campaign.signature ?? "");
  const [language, setLanguage] = useState(campaign.language);
  const [offer, setOffer] = useState(campaign.offer ?? "");
  const [proof, setProof] = useState(campaign.proof ?? "");

  const toggleDay = (day: number) => setDays(days.includes(day) ? days.filter((d) => d !== day) : [...days, day]);

  /** Only what changed is sent: an unchanged mailbox or voice never trips the "has emails" lock. */
  function identityChanges(): Partial<CampaignIdentity> {
    const changes: Partial<CampaignIdentity> = {};
    const text = (value: string) => value.trim() || null;
    if (Number(mailboxId) !== campaign.mailbox_id) changes.mailbox_id = Number(mailboxId);
    if (text(segment) !== campaign.segment) changes.segment = text(segment);
    if (text(role) !== campaign.target_title) changes.target_title = text(role);
    if (text(signature) !== campaign.signature) changes.signature = text(signature);
    if (language !== campaign.language) changes.language = language as "en" | "es";
    return changes;
  }

  /** What it offers and its proof can change at any time; like the rest, only when they did. */
  function writingChanges(): { offer?: string | null; proof?: string | null } {
    const changes: { offer?: string | null; proof?: string | null } = {};
    if ((offer.trim() || null) !== campaign.offer) changes.offer = offer.trim() || null;
    if ((proof.trim() || null) !== campaign.proof) changes.proof = proof.trim() || null;
    return changes;
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    update.mutate(
      {
        window_start: start,
        window_end: end,
        weekdays: [...days].sort((a, b) => a - b),
        default_timezone: zone.trim(),
        daily_limit: Number(limit),
        ...writingChanges(),
        ...identityChanges(),
      },
      { onSuccess: onDone },
    );
  }

  return (
    <form className="stack-form" onSubmit={submit} noValidate aria-label={`Edit ${campaign.name}`}>
      <div className="form-grid">
        <TextField label="Window start" type="time" value={start} onChange={(e) => setStart(e.target.value)} />
        <TextField label="Window end" type="time" value={end} onChange={(e) => setEnd(e.target.value)} />
        <TextField label="Default zone" maxLength={64} value={zone} onChange={(e) => setZone(e.target.value)} />
        <TextField label="Daily limit" type="number" min={1} max={10000} value={limit} onChange={(e) => setLimit(e.target.value)} />
      </div>
      <TextAreaField
        label="What you offer"
        rows={3}
        maxLength={OFFER_MAX}
        placeholder={OFFER_HINT}
        value={offer}
        onChange={(e) => setOffer(e.target.value)}
      />
      <TextAreaField
        label="Proof you may use (optional)"
        rows={3}
        maxLength={PROOF_MAX}
        placeholder={PROOF_HINT}
        value={proof}
        onChange={(e) => setProof(e.target.value)}
      />
      <fieldset className="weekdays">
        <legend>Days</legend>
        {WEEKDAYS.map(({ day, short }) => (
          <label key={day} className="check">
            <input type="checkbox" checked={days.includes(day)} onChange={() => toggleDay(day)} />
            {short}
          </label>
        ))}
      </fieldset>
      <fieldset className="stack-form" disabled={hasEmails}>
        <legend>Who sends and how</legend>
        {hasEmails && <p className="panel-note">{LOCKED_NOTE}</p>}
        <div className="form-grid">
          <SelectField label="Mailbox" value={mailboxId} onChange={(e) => setMailboxId(e.target.value)}>
            {mailboxes.map((mailbox) => (
              <option key={mailbox.id} value={mailbox.id}>
                {mailbox.address}
              </option>
            ))}
          </SelectField>
          <TextField label="Segment (optional)" maxLength={32} value={segment} onChange={(e) => setSegment(e.target.value)} />
          <TextField label="Target role" maxLength={200} value={role} onChange={(e) => setRole(e.target.value)} />
          <TextField label="Signature" maxLength={200} value={signature} onChange={(e) => setSignature(e.target.value)} />
          <SelectField label="Language" value={language} onChange={(e) => setLanguage(e.target.value)}>
            <option value="en">English</option>
            <option value="es">Spanish</option>
          </SelectField>
        </div>
      </fieldset>
      <ErrorAlert error={update.error} />
      <div className="row">
        <button className="btn btn-primary" type="submit" disabled={days.length === 0 || update.isPending}>
          Save campaign
        </button>
      </div>
    </form>
  );
}

/** Two clicks; the API refuses a campaign that already has contacts or emails (pause it). */
export function DeleteCampaign({ campaign }: { campaign: Campaign }) {
  const remove = useDeleteCampaign(campaign.id);
  const [asking, setAsking] = useState(false);
  return (
    <>
      {asking ? (
        <span className="row">
          <button className="btn btn-danger" type="button" disabled={remove.isPending} onClick={() => remove.mutate()}>
            Yes, delete it
          </button>
          <button className="btn btn-quiet" type="button" onClick={() => setAsking(false)}>
            Cancel
          </button>
        </span>
      ) : (
        <button className="btn btn-quiet" type="button" onClick={() => setAsking(true)}>
          Delete campaign
        </button>
      )}
      <ErrorAlert error={remove.error} />
    </>
  );
}
