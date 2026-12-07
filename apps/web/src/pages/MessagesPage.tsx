import { useState } from "react";
import { useSearchParams } from "react-router";
import { useCampaigns } from "../api/campaigns";
import { useMailboxes } from "../api/mailboxes";
import { MESSAGE_STATES, type MessageRow, type MessageState, useMessages } from "../api/messages";
import { formatDateTime } from "../lib/format";
import { SelectField } from "./fields";
import { MessageActions } from "./messages/MessageActions";
import { Pager } from "./Pager";

const PAGE_SIZE = 50;

export const STATE_LABELS: Record<MessageState, string> = {
  draft: "Draft",
  in_review: "In review",
  approved: "Approved",
  scheduled: "Scheduled",
  sending: "Sending",
  sent: "Sent",
  bounced: "Bounced",
  discarded: "Discarded",
  uncertain: "Uncertain",
};

/** Why a message was discarded or bounced, in words; an unknown code is shown as it is. */
const REASON_LABELS: Record<string, string> = {
  owner: "discarded by you",
  suppressed: "address suppressed",
  sequence_stopped: "sequence stopped",
  lead_discarded: "lead discarded",
  dry_run_contact: "test contact on a live mailbox",
  test_lead: "test lead: only the test addresses get mail",
};

function stateText(row: MessageRow): string {
  const label = STATE_LABELS[row.status as MessageState] ?? row.status;
  if (row.status === "sent" && row.dry_run) return `${label} (dry run, nothing left)`;
  return label;
}

/** The one moment that matters for this state: when it leaves, when it left, or the last change. */
function whenText(row: MessageRow): string {
  if (row.sent_at) return `Sent ${formatDateTime(row.sent_at)}`;
  if (row.scheduled_for) return `Leaves ${formatDateTime(row.scheduled_for)}`;
  return `Changed ${formatDateTime(row.updated_at)}`;
}

function MessageLine({ row }: { row: MessageRow }) {
  const who = [row.contact_name, row.email].filter(Boolean).join(", ");
  return (
    <tr>
      <td className="mono">#{row.id}</td>
      <td>
        <span>{row.company ?? "Unknown company"}</span>
        <span className="cell-sub">{who || "No contact"}</span>
      </td>
      <td>
        <span className="mono">{row.campaign}</span>
        <span className="cell-sub">
          {row.kind === "reply" ? "Reply" : row.step_number === 1 ? "First email" : `Follow-up ${row.step_number}`}
        </span>
      </td>
      <td>
        <span>{stateText(row)}</span>
        {row.reason && <span className="cell-sub">{REASON_LABELS[row.reason] ?? row.reason}</span>}
      </td>
      <td>{whenText(row)}</td>
      <td>
        <MessageActions row={row} />
      </td>
    </tr>
  );
}

const toNumber = (value: string) => (value === "" ? undefined : Number(value));

export function MessagesPage() {
  const [offset, setOffset] = useState(0);
  const [status, setStatus] = useState<MessageState | "">("");
  const [searchParams] = useSearchParams();
  // A campaign's "See its emails" link opens the list already filtered to it.
  const [campaignId, setCampaignId] = useState(() => searchParams.get("campaign")?.match(/^\d+$/)?.[0] ?? "");
  const [mailboxId, setMailboxId] = useState("");
  const campaigns = useCampaigns();
  const mailboxes = useMailboxes();
  const messages = useMessages({
    limit: PAGE_SIZE,
    offset,
    status: status || undefined,
    campaignId: toNumber(campaignId),
    mailboxId: toNumber(mailboxId),
  });

  /** A new filter always starts on the first page. */
  const filterWith = (set: (value: string) => void) => (value: string) => {
    set(value);
    setOffset(0);
  };

  return (
    <section aria-labelledby="messages-title" className="stack">
      <h1 id="messages-title" className="page-title">
        Messages
      </h1>
      <p className="page-status">
        Every email, whatever happened to it. An email that has not left yet can go back to Review or be cancelled here.
      </p>
      <div className="filter-bar">
        <SelectField label="State" value={status} onChange={(e) => filterWith((v) => setStatus(v as MessageState | ""))(e.target.value)}>
          <option value="">All states</option>
          {MESSAGE_STATES.map((state) => (
            <option key={state} value={state}>
              {STATE_LABELS[state]}
            </option>
          ))}
        </SelectField>
        <SelectField label="Campaign" value={campaignId} onChange={(e) => filterWith(setCampaignId)(e.target.value)}>
          <option value="">All campaigns</option>
          {campaigns.data?.map((campaign) => (
            <option key={campaign.id} value={campaign.id}>
              {campaign.name}
            </option>
          ))}
        </SelectField>
        <SelectField label="Mailbox" value={mailboxId} onChange={(e) => filterWith(setMailboxId)(e.target.value)}>
          <option value="">All mailboxes</option>
          {mailboxes.data?.map((mailbox) => (
            <option key={mailbox.id} value={mailbox.id}>
              {mailbox.address}
            </option>
          ))}
        </SelectField>
      </div>
      {messages.isPending && <p className="page-status">Loading…</p>}
      {messages.isError && (
        <p role="alert" className="alert alert-danger">
          {messages.error.message}
        </p>
      )}
      {messages.data?.items.length === 0 && <p className="page-status">No emails match.</p>}
      {messages.data && messages.data.items.length > 0 && (
        <table className="table" aria-label="Messages">
          <thead>
            <tr>
              <th scope="col">No.</th>
              <th scope="col">Company and contact</th>
              <th scope="col">Campaign</th>
              <th scope="col">State</th>
              <th scope="col">When</th>
              <th scope="col">Actions</th>
            </tr>
          </thead>
          <tbody>
            {messages.data.items.map((row) => (
              <MessageLine key={row.id} row={row} />
            ))}
          </tbody>
        </table>
      )}
      {messages.data && (
        <Pager
          offset={offset}
          pageSize={PAGE_SIZE}
          total={messages.data.total}
          noun="emails"
          settled={!messages.isPlaceholderData}
          onOffset={setOffset}
        />
      )}
    </section>
  );
}
