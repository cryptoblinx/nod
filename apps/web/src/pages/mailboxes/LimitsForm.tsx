import { type FormEvent, useEffect, useState } from "react";
import { type Mailbox, useSetMailboxLimits } from "../../api/mailboxes";
import { ErrorAlert, TextField } from "../fields";

/** The daily limit and the spacing of an existing mailbox (the first real day starts at 10). */
export function LimitsForm({ mailbox }: { mailbox: Mailbox }) {
  const save = useSetMailboxLimits();
  const [dailyLimit, setDailyLimit] = useState(String(mailbox.daily_limit));
  const [spacing, setSpacing] = useState(String(mailbox.spacing_minutes));

  // After a save (or another screen's change), show what the server holds now.
  useEffect(() => setDailyLimit(String(mailbox.daily_limit)), [mailbox.daily_limit]);
  useEffect(() => setSpacing(String(mailbox.spacing_minutes)), [mailbox.spacing_minutes]);

  const unchanged = dailyLimit === String(mailbox.daily_limit) && spacing === String(mailbox.spacing_minutes);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    save.mutate({ id: mailbox.id, limits: { daily_limit: Number(dailyLimit), spacing_minutes: Number(spacing) } });
  }

  return (
    <form className="stack-form" onSubmit={submit} noValidate aria-label="Limits of this mailbox">
      <div className="form-grid">
        <TextField
          label="Daily limit of this mailbox"
          type="number"
          min={1}
          max={30}
          value={dailyLimit}
          onChange={(e) => setDailyLimit(e.target.value)}
        />
        <TextField
          label="Spacing of this mailbox (minutes)"
          type="number"
          min={0}
          max={1440}
          value={spacing}
          onChange={(e) => setSpacing(e.target.value)}
        />
      </div>
      <ErrorAlert error={save.error} />
      <div className="row">
        <button className="btn" type="submit" disabled={unchanged || save.isPending}>
          Save limits
        </button>
      </div>
    </form>
  );
}
