import { type FormEvent, useState } from "react";
import { Link } from "react-router";
import { type ImportPreview, type ImportSheet, useCreateImport, usePreviewImport } from "../api/imports";
import { type Campaign, useCampaigns } from "../api/campaigns";
import { ErrorAlert, SelectField, TextField } from "./fields";
import { UploadedSheets } from "./contacts/UploadedSheets";
import { verdictLabel } from "./contacts/importLabels";

const ENTERS = "new_lead";
const rowsWord = (n: number) => `${n} row${n === 1 ? "" : "s"}`;

/** Why the leads of this campaign would not be written to yet. */
function campaignNotes(campaign: Campaign | undefined): string[] {
  if (!campaign || campaign.status === "active") return [];
  return [`${campaign.name} is paused: its leads wait until you resume it in Campaigns.`];
}

function PreviewPanel({
  preview,
  busy,
  onConfirm,
  onCancel,
}: {
  preview: ImportPreview;
  busy: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const summary =
    preview.entering === 0
      ? "No row of this sheet can be imported."
      : `${preview.entering} of ${rowsWord(preview.row_count)} will be imported into ${preview.campaign_name}.`;
  return (
    <section className="panel stack" aria-label={`Preview of ${preview.filename}`}>
      <h2 className="panel-title">Preview of {preview.filename}</h2>
      <p>{summary} Nothing is saved until you confirm. Open a group to see its rows.</p>
      {preview.groups.map((group) => {
        const label = `${verdictLabel(group.verdict)} (${group.count})`;
        return (
          <details key={group.verdict} aria-label={label} open={group.verdict !== ENTERS && preview.groups.length <= 3}>
            <summary>{label}</summary>
            <ul className="plain-list">
              {group.rows.map((row) => (
                <li key={row.sheet_row}>
                  <span className="mono">Row {row.sheet_row}</span> · {row.company ?? "No company"}
                  {` (${row.us_state ?? row.country})`}
                  {row.person && ` · ${row.person}`}
                  {row.detail && <span className="cell-sub">{row.detail}</span>}
                </li>
              ))}
            </ul>
          </details>
        );
      })}
      <div className="row">
        {preview.entering > 0 && (
          <button className="btn btn-primary" type="button" disabled={busy} onClick={onConfirm}>
            Import {rowsWord(preview.entering)}
          </button>
        )}
        <button className="btn btn-quiet" type="button" disabled={busy} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </section>
  );
}

/** The owner's own leads as a sheet: choose the campaign, preview, confirm. */
export function ImportLeadsPage() {
  const campaigns = useCampaigns();
  const preview = usePreviewImport();
  const create = useCreateImport();
  const [campaignId, setCampaignId] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [saved, setSaved] = useState<ImportSheet | null>(null);
  // The file input keeps its own value: a new key is the way to empty it after a save.
  const [fileInputKey, setFileInputKey] = useState(0);
  const saving = create.isPending;
  const options = campaigns.data ?? [];
  const notes = campaignNotes(options.find((campaign) => String(campaign.id) === campaignId));

  /** A new choice starts a new import: the old preview, error and "saved" message go. */
  function startOver() {
    setSaved(null);
    preview.reset();
    create.reset();
  }

  function handlePreview(event: FormEvent) {
    event.preventDefault();
    if (!file || !campaignId) return;
    startOver();
    preview.mutate({ campaignId: Number(campaignId), file });
  }

  function handleConfirm() {
    if (!file || !preview.data) return;
    create.mutate(
      { campaignId: preview.data.campaign_id, file },
      {
        onSuccess: (sheet) => {
          setSaved(sheet);
          preview.reset();
          // Forget the file, so the same sheet is not sent again by mistake.
          setFile(null);
          setFileInputKey((key) => key + 1);
        },
      },
    );
  }

  return (
    <section aria-labelledby="import-title" className="stack">
      <h1 id="import-title" className="page-title">
        Import leads
      </h1>
      <p className="page-status">
        Upload your own leads as an Excel or CSV sheet, up to 2,000 rows. Each row is a company with a job posting.
        Rows become leads in the campaign you pick, and nod takes them on its next pass.{" "}
        <Link to="/contacts">Back to Contacts</Link>
      </p>
      <section className="panel stack" aria-labelledby="import-sheet-title">
        <h2 id="import-sheet-title" className="panel-title">
          The sheet
        </h2>
        <p className="panel-note">
          Required columns: company, state, reason, link (the US state as two letters; the link of the job posting).
          Optional: posting_title, website, city, person, job_title, email. A row with person and email arrives with its contact
          ready. Start from a template:{" "}
          <a href="/api/imports/template" download>
            Excel template
          </a>{" "}
          or{" "}
          <a href="/api/imports/template?format=csv" download>
            CSV template
          </a>
          .
        </p>
        <form className="stack-form" aria-label="Import leads" onSubmit={handlePreview}>
          <SelectField
            label="Campaign"
            value={campaignId}
            disabled={saving}
            onChange={(event) => {
              setCampaignId(event.target.value);
              startOver();
            }}
          >
            <option value="">Choose a campaign</option>
            {options.map((campaign) => (
              <option key={campaign.id} value={campaign.id}>
                {campaign.name}
              </option>
            ))}
          </SelectField>
          {notes.map((note) => (
            <p key={note} className="alert alert-warn">
              {note}
            </p>
          ))}
          <TextField
            key={fileInputKey}
            label="Sheet (.xlsx or .csv)"
            type="file"
            accept=".xlsx,.csv"
            disabled={saving}
            onChange={(event) => {
              setFile(event.target.files?.[0] ?? null);
              startOver();
            }}
          />
          <div className="row">
            <button className="btn" type="submit" disabled={!file || !campaignId || preview.isPending || saving}>
              Preview
            </button>
          </div>
          <ErrorAlert error={campaigns.error} />
          <ErrorAlert error={preview.error} />
        </form>
      </section>
      {preview.data && (
        <PreviewPanel preview={preview.data} busy={saving} onConfirm={handleConfirm} onCancel={startOver} />
      )}
      <ErrorAlert error={create.error} />
      {saved && (
        <p role="status" className="alert">
          Saved {rowsWord(saved.saved_rows)} from {saved.filename}. They are leads in the campaign now; nod takes
          them on its next pass.
        </p>
      )}
      <UploadedSheets />
    </section>
  );
}
