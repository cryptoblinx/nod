import { type FormEvent, useState } from "react";
import { type NewCampaign, useCreateCampaign } from "../../api/campaigns";
import type { Mailbox } from "../../api/mailboxes";
import { ErrorAlert, SelectField, TextAreaField, TextField } from "../fields";
import { OFFER_HINT, OFFER_MAX, PROOF_HINT, PROOF_MAX } from "./offerText";
import { WEEKDAYS } from "./weekdays";

const INITIAL = {
  name: "",
  playbook: "",
  mailboxId: "",
  segment: "",
  windowStart: "07:00",
  windowEnd: "19:00",
  weekdays: [1, 2, 3, 4, 5],
  timezone: "",
  dailyLimit: "25",
  targetTitle: "",
  signature: "",
  offer: "",
  proof: "",
  language: "en" as "en" | "es",
};

function toCampaign(values: typeof INITIAL, mailboxId: number): NewCampaign {
  const campaign: NewCampaign = {
    name: values.name.trim(),
    mailbox_id: mailboxId,
    window_start: values.windowStart,
    window_end: values.windowEnd,
    weekdays: [...values.weekdays].sort((a, b) => a - b),
    daily_limit: Number(values.dailyLimit),
    language: values.language,
  };
  if (values.timezone.trim()) campaign.default_timezone = values.timezone.trim();
  if (values.playbook.trim()) campaign.playbook = values.playbook.trim();
  if (values.segment.trim()) campaign.segment = values.segment.trim();
  if (values.targetTitle.trim()) campaign.target_title = values.targetTitle.trim();
  if (values.signature.trim()) campaign.signature = values.signature.trim();
  if (values.offer.trim()) campaign.offer = values.offer.trim();
  if (values.proof.trim()) campaign.proof = values.proof.trim();
  return campaign;
}

type Props = { mailboxes: Mailbox[] };

/** A campaign is named here and sends from one of the mailboxes. */
export function CampaignForm({ mailboxes }: Props) {
  const create = useCreateCampaign();
  const [values, setValues] = useState(INITIAL);
  // Until a choice is made the first option is the one the select shows.
  const mailboxId = mailboxes.some((m) => String(m.id) === values.mailboxId) ? values.mailboxId : String(mailboxes[0]?.id ?? "");
  const set = <K extends keyof typeof INITIAL>(field: K, value: (typeof INITIAL)[K]) =>
    setValues((current) => ({ ...current, [field]: value }));
  const canSubmit = values.name.trim() !== "" && mailboxId !== "" && values.weekdays.length > 0 && !create.isPending;

  function toggleDay(day: number) {
    set("weekdays", values.weekdays.includes(day) ? values.weekdays.filter((d) => d !== day) : [...values.weekdays, day]);
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    create.mutate(toCampaign(values, Number(mailboxId)), { onSuccess: () => setValues(INITIAL) });
  }

  return (
    <form className="stack-form" onSubmit={submit} noValidate>
      <div className="form-grid">
        <TextField label="Name" maxLength={64} value={values.name} onChange={(e) => set("name", e.target.value)} />
        <TextField
          label="Playbook (optional)"
          maxLength={120}
          value={values.playbook}
          onChange={(e) => set("playbook", e.target.value)}
        />
        <SelectField label="Mailbox" value={mailboxId} onChange={(e) => set("mailboxId", e.target.value)}>
          {mailboxes.map((mailbox) => (
            <option key={mailbox.id} value={mailbox.id}>
              {mailbox.address}
            </option>
          ))}
        </SelectField>
        <TextField label="Segment (optional)" maxLength={32} value={values.segment} onChange={(e) => set("segment", e.target.value)} />
        <TextField label="Window start" type="time" value={values.windowStart} onChange={(e) => set("windowStart", e.target.value)} />
        <TextField label="Window end" type="time" value={values.windowEnd} onChange={(e) => set("windowEnd", e.target.value)} />
        <TextField label="Default zone" placeholder="Your zone (NOD_TIMEZONE)" maxLength={64} value={values.timezone} onChange={(e) => set("timezone", e.target.value)} />
        <TextField label="Daily limit" type="number" min={1} max={10000} value={values.dailyLimit} onChange={(e) => set("dailyLimit", e.target.value)} />
        <TextField label="Target role" maxLength={200} value={values.targetTitle} onChange={(e) => set("targetTitle", e.target.value)} />
        <TextField label="Signature" maxLength={200} value={values.signature} onChange={(e) => set("signature", e.target.value)} />
        <SelectField label="Language" value={values.language} onChange={(e) => set("language", e.target.value as "en" | "es")}>
          <option value="en">English</option>
          <option value="es">Spanish</option>
        </SelectField>
      </div>
      <TextAreaField
        label="What you offer"
        rows={3}
        maxLength={OFFER_MAX}
        placeholder={OFFER_HINT}
        value={values.offer}
        onChange={(e) => set("offer", e.target.value)}
      />
      <TextAreaField
        label="Proof you may use (optional)"
        rows={3}
        maxLength={PROOF_MAX}
        placeholder={PROOF_HINT}
        value={values.proof}
        onChange={(e) => set("proof", e.target.value)}
      />
      <fieldset className="weekdays">
        <legend>Days</legend>
        {WEEKDAYS.map(({ day, short }) => (
          <label key={day} className="check">
            <input type="checkbox" checked={values.weekdays.includes(day)} onChange={() => toggleDay(day)} />
            {short}
          </label>
        ))}
      </fieldset>
      {mailboxes.length === 0 && <p className="panel-note">Add a mailbox first: a campaign sends from one.</p>}
      <ErrorAlert error={create.error} />
      <div className="row">
        <button className="btn btn-primary" type="submit" disabled={!canSubmit}>
          Create campaign
        </button>
      </div>
    </form>
  );
}
