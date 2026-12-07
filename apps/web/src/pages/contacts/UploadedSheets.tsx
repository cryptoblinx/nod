import { Fragment, useState } from "react";
import { type ImportSheet, useImportRows, useImports } from "../../api/imports";
import { formatDateTime } from "../../lib/format";
import { ErrorAlert } from "../fields";
import { SHEET_COLUMNS, contactLabel, rowStateLabel } from "./importLabels";

const count = (sheet: ImportSheet, states: readonly string[]) =>
  states.reduce((total, state) => total + (sheet.row_states[state] ?? 0), 0);

function SheetRows({ sheet }: { sheet: ImportSheet }) {
  const rows = useImportRows(sheet.id);
  return (
    <section aria-label={`Rows of ${sheet.filename}`}>
      {rows.isPending && <p className="page-status">Loading…</p>}
      <ErrorAlert error={rows.error} />
      {rows.data && (
        <table className="table">
          <thead>
            <tr>
              <th scope="col">Row</th>
              <th scope="col">Company</th>
              <th scope="col">State</th>
              <th scope="col">Where it is</th>
              <th scope="col">Its contact</th>
            </tr>
          </thead>
          <tbody>
            {rows.data.map((row) => (
              <tr key={row.id}>
                <td>{row.sheet_row}</td>
                <td>
                  <span>{row.company}</span>
                  {row.person && <span className="cell-sub">{row.person}</span>}
                </td>
                <td>{row.us_state ?? row.country}</td>
                <td>{rowStateLabel(row.status, row.detail)}</td>
                <td>{contactLabel(row)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}

/** Every sheet the owner uploaded and how far its rows got. */
export function UploadedSheets() {
  const sheets = useImports();
  const [openId, setOpenId] = useState<number | null>(null);
  return (
    <section className="panel" aria-labelledby="uploaded-sheets-title">
      <h2 id="uploaded-sheets-title" className="panel-title">
        Uploaded sheets
      </h2>
      <p className="panel-note">
        Each saved row is a lead in its campaign. nod takes the qualified ones on its hourly pass and gives each its
        contact.
      </p>
      {sheets.isPending && <p className="page-status">Loading…</p>}
      <ErrorAlert error={sheets.error} />
      {sheets.data?.length === 0 && <p className="page-status">No sheets uploaded yet.</p>}
      {sheets.data && sheets.data.length > 0 && (
        <table className="table">
          <thead>
            <tr>
              <th scope="col">File</th>
              <th scope="col">Campaign</th>
              <th scope="col">Uploaded</th>
              <th scope="col">Rows saved</th>
              {SHEET_COLUMNS.map((column) => (
                <th key={column.label} scope="col">
                  {column.label}
                </th>
              ))}
              <th scope="col">Rows</th>
            </tr>
          </thead>
          <tbody>
            {sheets.data.map((sheet) => {
              const isOpen = openId === sheet.id;
              return (
                <Fragment key={sheet.id}>
                  <tr>
                    <td>{sheet.filename}</td>
                    <td className="mono">{sheet.campaign_name}</td>
                    <td>{formatDateTime(sheet.created_at)}</td>
                    <td>{`${sheet.saved_rows} of ${sheet.sheet_rows}`}</td>
                    {SHEET_COLUMNS.map((column) => (
                      <td key={column.label}>{count(sheet, column.states)}</td>
                    ))}
                    <td>
                      <button
                        className="btn btn-quiet"
                        type="button"
                        aria-expanded={isOpen}
                        aria-label={`${isOpen ? "Hide" : "Show"} rows of ${sheet.filename}`}
                        onClick={() => setOpenId(isOpen ? null : sheet.id)}
                      >
                        {isOpen ? "Hide" : "Show"}
                      </button>
                    </td>
                  </tr>
                  {isOpen && (
                    <tr>
                      <td colSpan={SHEET_COLUMNS.length + 5}>
                        <SheetRows sheet={sheet} />
                      </td>
                    </tr>
                  )}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      )}
    </section>
  );
}
