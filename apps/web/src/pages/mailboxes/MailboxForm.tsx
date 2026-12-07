import { type FormEvent, useState } from "react";
import { useCreateMailbox } from "../../api/mailboxes";
import { ErrorAlert, SelectField, TextField } from "../fields";

const INITIAL = {
  address: "",
  displayName: "",
  provider: "",
  timezone: "",
  dailyLimit: "30",
  spacingMinutes: "5",
  sendMode: "disabled" as "disabled" | "dry_run",
};

/** A new mailbox starts disabled or in dry run; live sending is not offered here at all. */
export function MailboxForm() {
  const create = useCreateMailbox();
  const [values, setValues] = useState(INITIAL);
  const set = <K extends keyof typeof INITIAL>(field: K, value: (typeof INITIAL)[K]) =>
    setValues((current) => ({ ...current, [field]: value }));
  const canSubmit =
    values.address.trim() !== "" && values.displayName.trim() !== "" && values.provider.trim() !== "" && !create.isPending;

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    create.mutate(
      {
        address: values.address.trim(),
        display_name: values.displayName.trim(),
        provider: values.provider.trim(),
        ...(values.timezone.trim() ? { timezone: values.timezone.trim() } : {}),
        daily_limit: Number(values.dailyLimit),
        spacing_minutes: Number(values.spacingMinutes),
        send_mode: values.sendMode,
      },
      { onSuccess: () => setValues(INITIAL) },
    );
  }

  return (
    <form className="stack-form" onSubmit={submit} noValidate>
      <div className="form-grid">
        <TextField label="Address" type="email" maxLength={320} value={values.address} onChange={(e) => set("address", e.target.value)} />
        <TextField label="Display name" maxLength={200} value={values.displayName} onChange={(e) => set("displayName", e.target.value)} />
        <TextField label="Provider" maxLength={200} value={values.provider} onChange={(e) => set("provider", e.target.value)} />
        <TextField label="Time zone" placeholder="Your zone (NOD_TIMEZONE)" maxLength={64} value={values.timezone} onChange={(e) => set("timezone", e.target.value)} />
        <TextField label="Daily limit" type="number" min={1} max={30} value={values.dailyLimit} onChange={(e) => set("dailyLimit", e.target.value)} />
        <TextField label="Spacing (minutes)" type="number" min={0} max={1440} value={values.spacingMinutes} onChange={(e) => set("spacingMinutes", e.target.value)} />
        <SelectField
          label="Mode for the new mailbox"
          value={values.sendMode}
          onChange={(e) => set("sendMode", e.target.value as "disabled" | "dry_run")}
        >
          <option value="disabled">Disabled</option>
          <option value="dry_run">Dry run</option>
        </SelectField>
      </div>
      <ErrorAlert error={create.error} />
      <div className="row">
        <button className="btn btn-primary" type="submit" disabled={!canSubmit}>
          Add mailbox
        </button>
      </div>
    </form>
  );
}
