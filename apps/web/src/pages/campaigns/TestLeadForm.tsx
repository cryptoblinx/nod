import { type FormEvent, useState } from "react";
import type { Campaign } from "../../api/campaigns";
import { type TestLead, useCreateTestLead } from "../../api/testLeads";
import { ErrorAlert, SelectField, TextField } from "../fields";

/** What comes next for the lead, from its campaign's state now: resuming the campaign later changes the answer. */
function addedText(lead: TestLead, campaigns: Campaign[]): string {
  const now = campaigns.find((campaign) => campaign.id === lead.campaign_id)?.status;
  const queued = now === undefined ? lead.queued : now === "active";
  const next = queued
    ? "nod takes it on its next pass. Then add its contact in Contacts, with one of your test addresses."
    : "It waits until the campaign is active.";
  return `Test lead added: ${lead.company}. ${next}`;
}

type Props = { campaigns: Campaign[] };

/** A made-up company in a campaign; only the owner's test addresses ever get mail for it. */
export function TestLeadForm({ campaigns }: Props) {
  const create = useCreateTestLead();
  const [campaignId, setCampaignId] = useState("");
  const [company, setCompany] = useState("");
  const chosen = campaigns.some((c) => String(c.id) === campaignId) ? campaignId : String(campaigns[0]?.id ?? "");

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const name = company.trim();
    const body = name ? { campaign_id: Number(chosen), company: name } : { campaign_id: Number(chosen) };
    create.mutate(body, { onSuccess: () => setCompany("") });
  }

  return (
    <section className="panel" aria-labelledby="test-lead-title">
      <h2 id="test-lead-title" className="panel-title">
        Test lead
      </h2>
      <form className="stack-form" onSubmit={submit} noValidate aria-label="Add test lead">
        <p className="panel-note">
          A made-up company, qualified, in the US, with a signal and no website: you add its contact by hand. Mail to
          it only ever goes to the addresses in NOD_TEST_RECIPIENTS, which must be set on the server.
        </p>
        <div className="form-grid">
          <SelectField label="Campaign of the test lead" value={chosen} onChange={(e) => setCampaignId(e.target.value)}>
            {campaigns.map((campaign) => (
              <option key={campaign.id} value={campaign.id}>
                {campaign.name}
              </option>
            ))}
          </SelectField>
          <TextField
            label="Company name (optional)"
            maxLength={120}
            value={company}
            onChange={(e) => setCompany(e.target.value)}
          />
        </div>
        <ErrorAlert error={create.error} />
        {create.data && (
          <p className="panel-note" role="status">
            {addedText(create.data, campaigns)}
          </p>
        )}
        <div className="row">
          <button className="btn" type="submit" disabled={create.isPending || chosen === ""}>
            Add test lead
          </button>
        </div>
      </form>
    </section>
  );
}
