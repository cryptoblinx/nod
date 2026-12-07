import { type FormEvent, useState } from "react";
import { FOOTER_PLACEHOLDERS, type Footer, type FooterAddress, useCreateFooter, useFooterAddress, useFooters } from "../api/footers";
import { addressProblem, previewFooter, unsubscribeHasWords } from "../lib/footerChecks";
import { formatDateTime } from "../lib/format";
import { ErrorAlert, TextAreaField, TextField } from "./fields";

const EXPLANATION =
  "A new version applies to the drafts written from now on. Each message already drafted goes out with the version it was approved with, because its approval covers the footer text.";
const UNSUBSCRIBE_HINT = "Put words next to the unsubscribe link that say what it is for, for example: To stop these emails: {unsubscribe_url}";

type Props = {
  current: Footer | undefined;
  configured: FooterAddress | undefined;
  /** Owned by the panel, so "saved" stays on screen when the form restarts from the new version. */
  create: ReturnType<typeof useCreateFooter>;
};

/** The address field starts empty when the version in force already uses the configured address. */
function startingAddress(current: Footer | undefined, configured: FooterAddress | undefined): string {
  if (!current) return "";
  return current.postal_address === configured?.address ? "" : current.postal_address;
}

function ConfiguredAddress({ configured }: { configured: FooterAddress | undefined }) {
  if (!configured) return null;
  if (!configured.address) {
    return <p className="pause-error">NOD_POSTAL_ADDRESS is not set: type the address in the field above.</p>;
  }
  return (
    <p className={configured.valid ? "panel-note" : "pause-error"}>
      Left empty, the footer uses NOD_POSTAL_ADDRESS: <span className="mono">{configured.address}</span>
      {!configured.valid && " (not a full address: type the real one above)"}
    </p>
  );
}

/** A new version, starting from the one in force so nothing is lost by retyping it. */
function NewVersionForm({ current, configured, create }: Props) {
  const [company, setCompany] = useState(current?.company ?? "");
  const [address, setDireccion] = useState(() => startingAddress(current, configured));
  const [body, setBody] = useState(current?.body ?? "");
  const missing = FOOTER_PLACEHOLDERS.filter((placeholder) => !body.includes(placeholder));
  const typedProblem = addressProblem(address);
  const usesConfigured = address.trim() === "";
  const configuredUnusable = usesConfigured && configured !== undefined && !configured.valid;
  const unsubscribeMissing = body !== "" && missing.length === 0 && !unsubscribeHasWords(body);
  const canSubmit =
    company.trim() !== "" &&
    body !== "" &&
    missing.length === 0 &&
    !unsubscribeMissing &&
    typedProblem === null &&
    !configuredUnusable;
  const shownAddress = usesConfigured ? (configured?.address ?? "") : address.trim();

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    create.mutate({ company: company.trim(), ...(address.trim() !== "" && { postal_address: address.trim() }), body });
  }

  return (
    <form className="stack-form" onSubmit={submit} noValidate>
      <h3 className="card-label">New footer version</h3>
      <p className="panel-note">{EXPLANATION}</p>
      {current && <p className="panel-note">The form starts from version {current.version}: change only what must change.</p>}
      <TextField label="Company" maxLength={200} value={company} onChange={(e) => setCompany(e.target.value)} />
      <TextField
        label="Postal address (leave empty to use the configured one)"
        maxLength={500}
        value={address}
        onChange={(e) => setDireccion(e.target.value)}
      />
      {typedProblem ? <p className="pause-error">{typedProblem}</p> : usesConfigured && <ConfiguredAddress configured={configured} />}
      <TextAreaField label="Footer text" rows={4} maxLength={2000} value={body} onChange={(e) => setBody(e.target.value)} />
      <p className="panel-note">
        The text must contain <span className="mono">{FOOTER_PLACEHOLDERS.join(" ")}</span>.
      </p>
      {body !== "" && missing.length > 0 && <p className="pause-error">The text still needs {missing.join(", ")}.</p>}
      {unsubscribeMissing && <p className="pause-error">{UNSUBSCRIBE_HINT}</p>}
      {body !== "" && (
        <figure className="footer-preview">
          <figcaption className="meta-label">What the recipient reads</figcaption>
          <p className="mono footer-text">{previewFooter(body, company.trim(), shownAddress)}</p>
        </figure>
      )}
      <ErrorAlert error={create.error} />
      <div className="row">
        <button className="btn btn-primary" type="submit" disabled={create.isPending || !canSubmit}>
          Save new version
        </button>
      </div>
    </form>
  );
}

export function FooterPanel() {
  const footers = useFooters();
  const configured = useFooterAddress();
  const create = useCreateFooter();
  const current = footers.data?.[0];
  const ready = footers.data !== undefined && !configured.isPending;
  return (
    <section className="panel" aria-labelledby="footer-title">
      <h2 id="footer-title" className="panel-title">
        Legal footer
      </h2>
      {footers.isPending && <p className="page-status">Loading…</p>}
      <ErrorAlert error={footers.error} />
      {footers.data && !current && <p className="panel-note">No footer version has been saved yet.</p>}
      {current && (
        <dl className="facts">
          <dt>In force</dt>
          <dd>Version {current.version}</dd>
          <dt>Since</dt>
          <dd>{formatDateTime(current.effective_from)}</dd>
          <dt>Company</dt>
          <dd>{current.company}</dd>
          <dt>Postal address</dt>
          <dd>
            {current.postal_address}
            {addressProblem(current.postal_address) && (
              <span className="cell-sub pause-error">Not a full address: save a new version with the real one.</span>
            )}
          </dd>
          <dt>Text</dt>
          <dd className="mono footer-text">{current.body}</dd>
        </dl>
      )}
      {/* Keyed by version so a saved version restarts the form from the new one. */}
      {ready && (
        <NewVersionForm key={current?.version ?? 0} current={current} configured={configured.data} create={create} />
      )}
      {create.isSuccess && (
        <p role="status" className="panel-note">
          Footer version saved.
        </p>
      )}
    </section>
  );
}
