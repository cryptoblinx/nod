import { useState } from "react";
import {
  type Campaign,
  type CampaignFigures,
  useCampaignFigures,
  useCampaigns,
  useSetCampaignState,
} from "../api/campaigns";
import { type Mailbox, useMailboxes } from "../api/mailboxes";
import { CampaignFiguresLine } from "./campaigns/CampaignFiguresLine";
import { CampaignForm } from "./campaigns/CampaignForm";
import { CampaignEditForm, DeleteCampaign } from "./campaigns/ScheduleForm";
import { StepsEditor } from "./campaigns/StepsEditor";
import { TestLeadForm } from "./campaigns/TestLeadForm";
import { WEEKDAYS } from "./campaigns/weekdays";
import { ErrorAlert } from "./fields";

const STATE_LABELS: Record<string, string> = { active: "Active", paused: "Paused" };
const LANGUAGE_LABELS: Record<string, string> = { en: "English", es: "Spanish" };

const clock = (time: string) => time.slice(0, 5);
const dayNames = (days: number[]) =>
  WEEKDAYS.filter(({ day }) => days.includes(day))
    .map(({ short }) => short)
    .join(", ");

type BlockProps = {
  campaign: Campaign;
  mailbox: Mailbox | undefined;
  mailboxes: Mailbox[];
  figures: CampaignFigures | undefined;
};

/** Emails other than discarded ones fix who sends the campaign and how. */
const hasEmails = (figures: CampaignFigures | undefined) =>
  Object.entries(figures?.by_status ?? {}).some(([state, count]) => state !== "discarded" && count > 0);

function CampaignBlock({ campaign, mailbox, mailboxes, figures }: BlockProps) {
  const setState = useSetCampaignState();
  const [editing, setEditing] = useState(false);
  const [scheduling, setScheduling] = useState(false);
  const headingId = `campaign-${campaign.id}`;
  const paused = campaign.status === "paused";
  return (
    <section className="panel" aria-labelledby={headingId}>
      <div className="row panel-head">
        <h3 id={headingId} className="panel-title">
          {campaign.name}
        </h3>
        <span className="badge badge-quiet">{STATE_LABELS[campaign.status] ?? campaign.status}</span>
      </div>
      <dl className="facts">
        <dt>Mailbox</dt>
        <dd>{mailbox?.address ?? `#${campaign.mailbox_id}`}</dd>
        <dt>Window</dt>
        <dd>
          {clock(campaign.window_start)}–{clock(campaign.window_end)}, {dayNames(campaign.weekdays)} (
          {campaign.default_timezone})
        </dd>
        <dt>Daily limit</dt>
        <dd>{campaign.daily_limit}</dd>
        <dt>Target role</dt>
        <dd>{campaign.target_title ?? "—"}</dd>
        <dt>Signature</dt>
        <dd>{campaign.signature ?? "—"}</dd>
        <dt>Offer</dt>
        <dd>{campaign.offer ?? "Not set: no email is written for this campaign until you say what you offer."}</dd>
        <dt>Language</dt>
        <dd>{LANGUAGE_LABELS[campaign.language] ?? campaign.language}</dd>
        {figures && <CampaignFiguresLine figures={figures} />}
      </dl>
      <ErrorAlert error={setState.error} />
      <div className="row">
        {paused ? (
          <button
            className="btn"
            type="button"
            disabled={setState.isPending}
            onClick={() => setState.mutate({ id: campaign.id, verb: "resume" })}
          >
            Resume
          </button>
        ) : (
          <button
            className="btn"
            type="button"
            disabled={setState.isPending}
            onClick={() => setState.mutate({ id: campaign.id, verb: "pause" })}
          >
            Pause
          </button>
        )}
        <button className="btn btn-quiet" type="button" aria-expanded={editing} onClick={() => setEditing(!editing)}>
          {editing ? "Hide sequence" : "Edit sequence"}
        </button>
        <button className="btn btn-quiet" type="button" aria-expanded={scheduling} onClick={() => setScheduling(!scheduling)}>
          {scheduling ? "Hide edit" : "Edit campaign"}
        </button>
        <DeleteCampaign campaign={campaign} />
      </div>
      {scheduling && (
        <CampaignEditForm
          campaign={campaign}
          mailboxes={mailboxes}
          hasEmails={hasEmails(figures)}
          onDone={() => setScheduling(false)}
        />
      )}
      {editing && <StepsEditor campaignId={campaign.id} />}
    </section>
  );
}

export function CampaignsPage() {
  const mailboxes = useMailboxes();
  const campaigns = useCampaigns();
  const figures = useCampaignFigures();
  const figuresOf = (id: number) => figures.data?.find((entry) => entry.campaign_id === id);
  const mailboxOf = (id: number) => mailboxes.data?.find((mailbox) => mailbox.id === id);
  return (
    <section aria-labelledby="campaigns-title" className="stack">
      <h1 id="campaigns-title" className="page-title">
        Campaigns
      </h1>
      <section className="panel" aria-labelledby="new-campaign-title">
        <h2 id="new-campaign-title" className="panel-title">
          New campaign
        </h2>
        <p className="panel-note">
          A campaign has a name, a mailbox it sends from and a sending window. Add its leads from a sheet in Contacts.
        </p>
        {mailboxes.isPending && <p className="page-status">Loading…</p>}
        <ErrorAlert error={mailboxes.error} />
        {mailboxes.data && <CampaignForm mailboxes={mailboxes.data} />}
      </section>
      {campaigns.data && campaigns.data.length > 0 && <TestLeadForm campaigns={campaigns.data} />}
      <h2 className="panel-title">Existing campaigns</h2>
      {campaigns.isPending && <p className="page-status">Loading…</p>}
      <ErrorAlert error={campaigns.error} />
      {campaigns.data?.length === 0 && <p className="page-status">No campaigns yet.</p>}
      {campaigns.data?.map((campaign) => (
        <CampaignBlock
          key={campaign.id}
          campaign={campaign}
          mailbox={mailboxOf(campaign.mailbox_id)}
          mailboxes={mailboxes.data ?? []}
          figures={figuresOf(campaign.id)}
        />
      ))}
    </section>
  );
}
