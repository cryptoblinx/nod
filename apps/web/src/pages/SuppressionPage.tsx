import { type FormEvent, useState } from "react";
import { useAddSuppression, useImportSuppression, useSuppression } from "../api/suppression";
import { formatDateTime } from "../lib/format";
import { ErrorAlert, TextAreaField, TextField } from "./fields";
import { Pager } from "./Pager";

const PAGE_SIZE = 50;
/** The API rejects a longer search. */
const SEARCH_MAX_LENGTH = 320;

const REASON_LABELS: Record<string, string> = {
  unsubscribed: "Unsubscribed",
  hard_bounce: "Hard bounce",
  do_not_contact: "Asked not to be contacted",
  customer: "Client",
  manual: "Added by hand",
  spam_complaint: "Complaint",
};

function AddOne() {
  const add = useAddSuppression();
  const [value, setValue] = useState("");

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    add.mutate(value.trim(), { onSuccess: () => setValue("") });
  }

  return (
    <form className="stack-form" onSubmit={submit} noValidate>
      <h2 className="panel-title">Add one</h2>
      <TextField label="Address or domain" maxLength={1000} value={value} onChange={(e) => setValue(e.target.value)} />
      <ErrorAlert error={add.error} />
      <div className="row">
        <button className="btn btn-primary" type="submit" disabled={add.isPending || value.trim() === ""}>
          Add
        </button>
      </div>
    </form>
  );
}

function ImportMany() {
  const run = useImportSuppression();
  const [text, setText] = useState("");

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    run.mutate(text, { onSuccess: () => setText("") });
  }

  return (
    <form className="stack-form" onSubmit={submit} noValidate>
      <h2 className="panel-title">Import a list</h2>
      <TextAreaField
        label="Import (one address or domain per line)"
        rows={5}
        value={text}
        onChange={(e) => setText(e.target.value)}
      />
      <ErrorAlert error={run.error} />
      {run.data && (
        <p role="status" aria-label="Import result" className="panel-note">
          <strong>Added</strong> {run.data.added} · <strong>Existing</strong> {run.data.existing} ·{" "}
          <strong>Invalid</strong> {run.data.invalid}
        </p>
      )}
      <div className="row">
        <button className="btn btn-primary" type="submit" disabled={run.isPending || text.trim() === ""}>
          Import
        </button>
      </div>
    </form>
  );
}

export function SuppressionPage() {
  const [offset, setOffset] = useState(0);
  const [input, setInput] = useState("");
  const [q, setQ] = useState("");
  const list = useSuppression({ limit: PAGE_SIZE, offset, q });

  function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setOffset(0);
    setQ(input.trim());
  }

  return (
    <section aria-labelledby="suppression-title" className="stack">
      <h1 id="suppression-title" className="page-title">
        Suppression
      </h1>
      <p className="page-status">
        Addresses and domains that are never contacted. An unsubscribe lands here by itself.
      </p>
      <div className="split">
        <AddOne />
        <ImportMany />
      </div>
      <form className="filter-bar" onSubmit={search}>
        <TextField
          label="Search"
          maxLength={SEARCH_MAX_LENGTH}
          value={input}
          onChange={(e) => setInput(e.target.value)}
        />
        <button className="btn" type="submit">
          Search
        </button>
      </form>
      <ErrorAlert error={list.error} />
      <table className="table">
        <thead>
          <tr>
            <th scope="col">Type</th>
            <th scope="col">Value</th>
            <th scope="col">Reason</th>
            <th scope="col">Origin</th>
            <th scope="col">Date</th>
          </tr>
        </thead>
        <tbody>
          {list.data?.items.map((row) => (
            <tr key={row.id}>
              <td>{row.kind === "domain" ? "Domain" : "Email"}</td>
              <td className="mono">{row.value}</td>
              <td>{REASON_LABELS[row.reason] ?? row.reason}</td>
              <td>{row.source ?? "—"}</td>
              <td className="mono">{formatDateTime(row.created_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {list.data && (
        <Pager
          offset={offset}
          pageSize={PAGE_SIZE}
          total={list.data.total}
          noun="entries"
          settled={!list.isPlaceholderData}
          onOffset={setOffset}
        />
      )}
    </section>
  );
}
