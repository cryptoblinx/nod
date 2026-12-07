import { type FormEvent, useState } from "react";
import { type Step, useSaveSequence, useSequence } from "../../api/campaigns";
import { ErrorAlert, SelectField, TextAreaField, TextField } from "../fields";

/** Five steps with three variants each, as the API allows. */
const STEP_NUMBERS = [1, 2, 3, 4, 5];
const VARIANTS = ["A", "B", "C"];
const MAX_ROWS = STEP_NUMBERS.length * VARIANTS.length;

/** Fields stay strings while typing so a number box can be emptied. */
type Row = { step: string; variant: string; wait_days: string; instructions: string };

const toRow = (step: Step): Row => ({
  step: String(step.step),
  variant: step.variant,
  wait_days: String(step.wait_days),
  instructions: step.instructions,
});
const toStep = (row: Row): Step => ({
  step: Number(row.step),
  variant: row.variant,
  wait_days: Number(row.wait_days) || 0,
  instructions: row.instructions.trim(),
});

function StepsForm({ campaignId, initial }: { campaignId: number; initial: Step[] }) {
  const save = useSaveSequence(campaignId);
  const [rows, setRows] = useState<Row[]>(() => initial.map(toRow));
  const complete = rows.every((row) => row.instructions.trim() !== "");

  function change(next: Row[]) {
    save.reset();
    setRows(next);
  }

  const update = (index: number, patch: Partial<Row>) =>
    change(rows.map((row, at) => (at === index ? { ...row, ...patch } : row)));

  function addStep() {
    const last = rows[rows.length - 1];
    const next = last ? Math.min(Number(last.step) + 1, STEP_NUMBERS.length) : 1;
    change([...rows, { step: String(next), variant: "A", wait_days: "0", instructions: "" }]);
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    save.mutate(rows.map(toStep));
  }

  return (
    <form className="stack-form" onSubmit={submit} noValidate>
      {rows.length === 0 && <p className="panel-note">No steps yet. Add the first email of the sequence.</p>}
      {rows.map((row, index) => (
        // Rows have no identity of their own; they are only ever added at the end or removed whole.
        <fieldset className="step-row" key={`step-${index}`} aria-label={`Step row ${index + 1}`}>
          <div className="form-grid">
            <SelectField label="Step" value={row.step} onChange={(e) => update(index, { step: e.target.value })}>
              {STEP_NUMBERS.map((number) => (
                <option key={number} value={number}>
                  {number}
                </option>
              ))}
            </SelectField>
            <SelectField label="Variant" value={row.variant} onChange={(e) => update(index, { variant: e.target.value })}>
              {VARIANTS.map((variant) => (
                <option key={variant} value={variant}>
                  {variant}
                </option>
              ))}
            </SelectField>
            <TextField
              label="Wait days"
              type="number"
              min={0}
              max={365}
              value={row.wait_days}
              onChange={(e) => update(index, { wait_days: e.target.value })}
            />
          </div>
          <TextAreaField
            label="Instructions"
            rows={3}
            maxLength={4000}
            value={row.instructions}
            onChange={(e) => update(index, { instructions: e.target.value })}
          />
          <div className="row">
            <button className="btn btn-quiet" type="button" onClick={() => change(rows.filter((_, at) => at !== index))}>
              Remove step
            </button>
          </div>
        </fieldset>
      ))}
      <ErrorAlert error={save.error} />
      {save.isSuccess && (
        <p role="status" className="panel-note">
          Sequence saved.
        </p>
      )}
      <div className="row">
        <button className="btn" type="button" disabled={rows.length >= MAX_ROWS} onClick={addStep}>
          Add step
        </button>
        <button className="btn btn-primary" type="submit" disabled={save.isPending || !complete}>
          Save sequence
        </button>
      </div>
    </form>
  );
}

export function StepsEditor({ campaignId }: { campaignId: number }) {
  const sequence = useSequence(campaignId);
  if (sequence.isPending) return <p className="page-status">Loading…</p>;
  if (sequence.isError) return <ErrorAlert error={sequence.error} />;
  return <StepsForm campaignId={campaignId} initial={sequence.data.steps} />;
}
