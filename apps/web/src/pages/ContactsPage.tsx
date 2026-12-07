import { Fragment, useState } from "react";
import { Link } from "react-router";
import { type ContactRow, type Verification, useContacts } from "../api/contacts";
import { AcceptDoubtful } from "./contacts/AcceptDoubtful";
import { ContactForm } from "./contacts/ContactForm";
import { RemoveContact } from "./contacts/RemoveContact";
import { formatDateTime } from "../lib/format";
import { Pager } from "./Pager";

const PAGE_SIZE = 50;

const CONTACT_STATE_LABELS: Record<string, string> = {
  awaiting_person: "Decision-maker pending",
  ready: "Ready",
  rejected: "Removed",
  risky: "Doubtful",
};
const VERIFICATION_LABELS: Record<Verification, string> = {
  unverified: "Not verified",
  deliverable: "Deliverable",
  undeliverable: "Undeliverable",
  accept_all: "Catch-all",
  unknown: "Unknown",
};
const DOUBTFUL = "risky";
const REMOVED = "rejected";
const MESSAGE_STATE_LABELS: Record<string, string> = {
  sent: "Sent",
  scheduled: "Scheduled",
  in_review: "In review",
  draft: "Draft",
  discarded: "Discarded",
  bounced: "Bounced",
  uncertain: "Uncertain",
};

/** The label for the last message of a contact; a dry-run send is never shown as a real one. */
export function messageLabel(row: Pick<ContactRow, "last_message_status" | "last_message_dry_run">): string {
  const state = row.last_message_status;
  if (state === null) return "No message";
  if (state === "sent" && row.last_message_dry_run) return "Sent (dry-run)";
  return MESSAGE_STATE_LABELS[state] ?? state;
}

type Company = { leadId: string; name: string; website: string | null; contacts: ContactRow[] };

/** The API lists contacts company by company; consecutive rows of one lead make one group. */
function groupByCompany(rows: ContactRow[]): Company[] {
  const groups: Company[] = [];
  for (const row of rows) {
    const last = groups[groups.length - 1];
    if (last && last.leadId === row.lead_id) last.contacts.push(row);
    else groups.push({ leadId: row.lead_id, name: row.company ?? "Unnamed company", website: row.website, contacts: [row] });
  }
  return groups;
}

/** Which form is open in a company block: filling a pending contact, editing one, or adding another. */
type OpenForm = { kind: "fill" | "edit"; contactId: number } | { kind: "add" } | null;

const EDITABLE_STATES = new Set(["ready", "risky"]);
// The last message (discarded ones aside) still waits for the owner: the contact can be corrected.
const EDITABLE_MESSAGE_STATES = new Set([null, "draft", "in_review"]);

const canEdit = (contact: ContactRow) =>
  EDITABLE_STATES.has(contact.status) && EDITABLE_MESSAGE_STATES.has(contact.last_message_status);

/** When a removed contact was removed and by whom ("user:admin" is shown as "admin"). */
function removedText(contact: ContactRow): string {
  const when = contact.removed_at ? formatDateTime(contact.removed_at) : "an unknown date";
  const who = contact.removed_by ? ` by ${contact.removed_by.replace(/^user:/, "")}` : "";
  return `Removed on ${when}${who}`;
}

function ContactActions({ contact, onEdit }: { contact: ContactRow; onEdit: () => void }) {
  if (contact.status === REMOVED) return null;
  const name = contact.name ?? "this contact";
  return (
    <div className="row">
      {canEdit(contact) && (
        <button className="btn" type="button" aria-label={`Edit ${name}`} onClick={onEdit}>
          Edit
        </button>
      )}
      <RemoveContact contactId={contact.contact_id} name={name} />
    </div>
  );
}

function CompanyBlock({ company }: { company: Company }) {
  const [open, setOpen] = useState<OpenForm>(null);
  const headingId = `company-${company.leadId}`;
  const close = () => setOpen(null);
  const isOpenFor = (contactId: number) => open !== null && open.kind !== "add" && open.contactId === contactId;
  return (
    <section className="panel" aria-labelledby={headingId}>
      <h2 id={headingId} className="panel-title">
        {company.name}
      </h2>
      {company.website && <p className="panel-note mono">{company.website}</p>}
      <table className="table">
        <thead>
          <tr>
            <th scope="col">Decision-maker</th>
            <th scope="col">Role</th>
            <th scope="col">Source</th>
            <th scope="col">Contact</th>
            <th scope="col">Address check</th>
            <th scope="col">Last message</th>
            <th scope="col">Actions</th>
          </tr>
        </thead>
        <tbody>
          {company.contacts.map((contact) => (
            <Fragment key={contact.contact_id}>
              <tr>
                <td>
                  {contact.name ? (
                    <>
                      <span>{contact.name}</span>
                      {contact.email && <span className="cell-sub mono">{contact.email}</span>}
                    </>
                  ) : (
                    <>
                      <span className="cell-sub">No decision-maker yet</span>
                      {!isOpenFor(contact.contact_id) && (
                        <button
                          className="btn"
                          type="button"
                          onClick={() => setOpen({ kind: "fill", contactId: contact.contact_id })}
                        >
                          Add decision-maker
                        </button>
                      )}
                    </>
                  )}
                </td>
                <td>{contact.job_title ?? "—"}</td>
                <td>
                  <span>{contact.source_detail ?? contact.source ?? "—"}</span>
                  {contact.email_verified && <span className="badge badge-ok">verified</span>}
                </td>
                <td>
                  <span>{CONTACT_STATE_LABELS[contact.status] ?? contact.status}</span>
                  {contact.removed_at && <span className="cell-sub">{removedText(contact)}</span>}
                </td>
                <td>
                  <span>{VERIFICATION_LABELS[contact.verification] ?? contact.verification}</span>
                  {contact.status === DOUBTFUL && <AcceptDoubtful contactId={contact.contact_id} />}
                </td>
                <td>{messageLabel(contact)}</td>
                <td>
                  {contact.name && !isOpenFor(contact.contact_id) && (
                    <ContactActions
                      contact={contact}
                      onEdit={() => setOpen({ kind: "edit", contactId: contact.contact_id })}
                    />
                  )}
                </td>
              </tr>
              {isOpenFor(contact.contact_id) && (
                <tr>
                  <td colSpan={7}>
                    <ContactForm
                      leadId={contact.lead_id}
                      editing={open?.kind === "edit" ? contact : undefined}
                      onDone={close}
                    />
                  </td>
                </tr>
              )}
            </Fragment>
          ))}
        </tbody>
      </table>
      {open?.kind === "add" ? (
        <ContactForm leadId={company.leadId} onDone={close} />
      ) : (
        <div className="row">
          <button className="btn btn-quiet" type="button" onClick={() => setOpen({ kind: "add" })}>
            Add another contact
          </button>
        </div>
      )}
    </section>
  );
}

type Filter = "all" | "doubtful" | "removed";
const FILTER_STATE: Record<Filter, "risky" | "rejected" | undefined> = {
  all: undefined,
  doubtful: DOUBTFUL,
  removed: REMOVED,
};
const EMPTY_TEXT: Record<Filter, string> = {
  all: "No contacts yet.",
  doubtful: "No doubtful contacts.",
  removed: "No removed contacts.",
};

export function ContactsPage() {
  const [offset, setOffset] = useState(0);
  const [filter, setFilter] = useState<Filter>("all");
  const contacts = useContacts({ limit: PAGE_SIZE, offset, status: FILTER_STATE[filter] });
  function choose(next: Filter) {
    setFilter(next);
    setOffset(0);
  }
  const groups = groupByCompany(contacts.data?.items ?? []);
  return (
    <section aria-labelledby="contacts-title" className="stack">
      <h1 id="contacts-title" className="page-title">
        Contacts
      </h1>
      <p className="page-status">
        The decision-maker of each company, where the name comes from, and what happened to the last message.
      </p>
      <div className="row" role="group" aria-label="Show contacts">
        <button className="btn" type="button" aria-pressed={filter === "all"} onClick={() => choose("all")}>
          All
        </button>
        <button className="btn" type="button" aria-pressed={filter === "doubtful"} onClick={() => choose("doubtful")}>
          Doubtful
        </button>
        <button className="btn" type="button" aria-pressed={filter === "removed"} onClick={() => choose("removed")}>
          Show removed
        </button>
        <Link className="btn btn-primary" to="/contacts/import">
          Import leads
        </Link>
      </div>
      {filter === "doubtful" && (
        <p className="page-status">
          These addresses sit on a catch-all domain, which accepts any mailbox name. Nothing is sent to them until you accept.
        </p>
      )}
      {filter === "removed" && (
        <p className="page-status">
          Contacts you removed. Nothing is written to them; they are kept here with what was last sent.
        </p>
      )}
      {contacts.isPending && <p className="page-status">Loading…</p>}
      {contacts.isError && (
        <p role="alert" className="alert alert-danger">
          {contacts.error.message}
        </p>
      )}
      {contacts.data?.items.length === 0 && (
        <p className="page-status">{EMPTY_TEXT[filter]}</p>
      )}
      {groups.map((company) => (
        <CompanyBlock key={`${company.leadId}-${company.contacts[0].contact_id}`} company={company} />
      ))}
      {contacts.data && (
        <Pager
          offset={offset}
          pageSize={PAGE_SIZE}
          total={contacts.data.total}
          noun="contacts"
          settled={!contacts.isPlaceholderData}
          onOffset={setOffset}
        />
      )}
    </section>
  );
}
