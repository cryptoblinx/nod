import { type FormEvent, useState } from "react";
import { useAudit } from "../api/audit";
import { formatDateTime } from "../lib/format";

const PAGE_SIZE = 50;
/** The API rejects a longer action filter. */
const ACTION_MAX_LENGTH = 64;

function rangeLabel(offset: number, total: number): string {
  if (total === 0) return "0 events";
  return `${offset + 1}–${Math.min(offset + PAGE_SIZE, total)} of ${total}`;
}

export function AuditLogPage() {
  const [offset, setOffset] = useState(0);
  const [actionInput, setActionInput] = useState("");
  const [action, setAction] = useState("");
  const audit = useAudit({ limit: PAGE_SIZE, offset, action });
  const total = audit.data?.total ?? 0;
  // While the next page loads, the old rows stay up; hold the pager still so a quick second click
  // cannot skip a page and the range always describes the rows on screen.
  const settled = !audit.isPlaceholderData;

  function applyFilter(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setOffset(0);
    setAction(actionInput.trim());
  }

  return (
    <section aria-labelledby="audit-title" className="stack">
      <h1 id="audit-title" className="page-title">
        Audit log
      </h1>
      <form className="filter-bar" onSubmit={applyFilter}>
        <label className="field field-inline">
          <span>Action</span>
          <input
            value={actionInput}
            maxLength={ACTION_MAX_LENGTH}
            onChange={(event) => setActionInput(event.target.value)}
            placeholder="auth.login"
          />
        </label>
        <button className="btn" type="submit">
          Filter
        </button>
      </form>
      {audit.isError && (
        <p role="alert" className="alert alert-danger">
          {audit.error.message}
        </p>
      )}
      <table className="table">
        <thead>
          <tr>
            <th scope="col">Time</th>
            <th scope="col">Actor</th>
            <th scope="col">Action</th>
            <th scope="col">Entity</th>
            <th scope="col">Details</th>
          </tr>
        </thead>
        <tbody>
          {audit.data?.items.map((event) => (
            <tr key={event.id}>
              <td className="mono">{formatDateTime(event.at)}</td>
              <td>{event.actor}</td>
              <td className="mono">{event.action}</td>
              <td>{event.entity ? `${event.entity} ${event.entity_id ?? ""}`.trim() : "—"}</td>
              <td className="mono details">
                {Object.keys(event.details).length ? JSON.stringify(event.details) : "—"}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {audit.isPending && <p className="page-status">Loading…</p>}
      {audit.data && audit.data.items.length === 0 && <p className="page-status">No events.</p>}
      <div className="pager">
        <span>{audit.data ? rangeLabel(audit.data.offset, audit.data.total) : ""}</span>
        <button
          className="btn btn-quiet"
          type="button"
          disabled={offset === 0 || !settled}
          onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
        >
          Previous
        </button>
        <button
          className="btn btn-quiet"
          type="button"
          disabled={offset + PAGE_SIZE >= total || !settled}
          onClick={() => setOffset(offset + PAGE_SIZE)}
        >
          Next
        </button>
      </div>
    </section>
  );
}
