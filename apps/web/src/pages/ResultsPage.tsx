import { type FormEvent, useState } from "react";
import { OUTCOME_TYPES, type OutcomeType, type NewOutcome, useAddOutcome, useResults } from "../api/results";
import { formatPercent, formatUsdCents } from "../lib/format";
import { ErrorAlert, SelectField, TextAreaField, TextField } from "./fields";

const OUTCOME_LABELS: Record<OutcomeType, string> = {
  meeting: "Meeting held",
  diagnostic_sold: "Diagnostic sold",
  not_interested: "Not interested",
};

const today = () => new Date().toISOString().slice(0, 10);

function OutcomeForm() {
  const add = useAddOutcome();
  const [messageId, setMessageId] = useState("");
  const [kind, setKind] = useState<OutcomeType>("meeting");
  const [occurredOn, setOccurredOn] = useState(today);
  const [notes, setNotes] = useState("");
  const [amount, setAmount] = useState("");

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const outcome: NewOutcome = { kind, occurred_on: occurredOn };
    if (notes.trim()) outcome.notes = notes.trim();
    if (amount.trim()) outcome.amount = Number(amount);
    add.mutate(
      { messageId: Number(messageId), outcome },
      {
        onSuccess: () => {
          setMessageId("");
          setNotes("");
          setAmount("");
        },
      },
    );
  }

  return (
    <form className="stack-form" onSubmit={submit} noValidate>
      <div className="form-grid">
        <TextField label="Message id" type="number" min={1} value={messageId} onChange={(e) => setMessageId(e.target.value)} />
        <SelectField label="Outcome" value={kind} onChange={(e) => setKind(e.target.value as OutcomeType)}>
          {OUTCOME_TYPES.map((type) => (
            <option key={type} value={type}>
              {OUTCOME_LABELS[type]}
            </option>
          ))}
        </SelectField>
        <TextField label="Date" type="date" value={occurredOn} onChange={(e) => setOccurredOn(e.target.value)} />
        <TextField label="Amount (USD)" type="number" min={0} step="0.01" value={amount} onChange={(e) => setAmount(e.target.value)} />
      </div>
      <TextAreaField label="Notes" rows={2} maxLength={2000} value={notes} onChange={(e) => setNotes(e.target.value)} />
      <ErrorAlert error={add.error} />
      {add.isSuccess && (
        <p role="status" className="panel-note">
          Outcome recorded.
        </p>
      )}
      <div className="row">
        <button
          className="btn btn-primary"
          type="submit"
          disabled={add.isPending || Number(messageId) < 1 || occurredOn === ""}
        >
          Record outcome
        </button>
      </div>
    </form>
  );
}

export function ResultsPage() {
  const results = useResults();
  return (
    <section aria-labelledby="results-title" className="stack">
      <h1 id="results-title" className="page-title">
        Results
      </h1>
      {results.isPending && <p className="page-status">Loading…</p>}
      <ErrorAlert error={results.error} />
      {results.data && (
        <>
          <dl className="stats">
            <div className="stat">
              <dt className="card-label">Total cost</dt>
              <dd className="card-value">
                {formatUsdCents(results.data.cost_usd_total)}
                {!results.data.cost_complete && <span className="card-note"> partial</span>}
              </dd>
            </div>
            <div className="stat">
              <dt className="card-label">Cost per lead</dt>
              <dd className="card-value">{formatUsdCents(results.data.cost_per_lead)}</dd>
            </div>
          </dl>
          {results.data.rows.length === 0 ? (
            <p className="page-status">No messages have been sent yet.</p>
          ) : (
            <table className="table" aria-label="Results by segment, variant and step">
              <thead>
                <tr>
                  <th scope="col">Segment</th>
                  <th scope="col">Variant</th>
                  <th scope="col">Step</th>
                  <th scope="col">Sent</th>
                  <th scope="col">Delivered</th>
                  <th scope="col">Delivery rate</th>
                  <th scope="col">Replies</th>
                  <th scope="col">Reply rate</th>
                  <th scope="col">Meetings</th>
                  <th scope="col">Meeting rate</th>
                </tr>
              </thead>
              <tbody>
                {results.data.rows.map((row) => (
                  <tr key={`${row.segment}-${row.variant}-${row.step_number}`}>
                    <td>{row.segment ?? "No segment"}</td>
                    <td>{row.variant ?? "—"}</td>
                    <td>{row.step_number}</td>
                    <td>{row.sent}</td>
                    <td>{row.delivered}</td>
                    <td>{formatPercent(row.delivery_rate)}</td>
                    <td>{row.replies}</td>
                    <td>{formatPercent(row.reply_rate)}</td>
                    <td>{row.meetings}</td>
                    <td>{formatPercent(row.meeting_rate)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </>
      )}
      <section className="panel" aria-labelledby="outcome-title">
        <h2 id="outcome-title" className="panel-title">
          Record an outcome
        </h2>
        <p className="panel-note">Use the id of a message that was sent.</p>
        <OutcomeForm />
      </section>
    </section>
  );
}
