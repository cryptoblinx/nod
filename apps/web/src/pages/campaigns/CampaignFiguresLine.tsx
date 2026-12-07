import { Link } from "react-router";
import type { CampaignFigures } from "../../api/campaigns";

/** The states worth a number on the campaign, in the order an email moves through them. */
const SHOWN: [string, string][] = [
  ["draft", "drafts"],
  ["in_review", "in review"],
  ["scheduled", "scheduled"],
  ["sent", "sent"],
  ["bounced", "bounced"],
  ["uncertain", "uncertain"],
  ["discarded", "discarded"],
];

/** Today's count against the limit, then the emails by state, with a way into the list. */
export function CampaignFiguresLine({ figures }: { figures: CampaignFigures }) {
  const parts = SHOWN.filter(([state]) => (figures.by_status[state] ?? 0) > 0).map(
    ([state, label]) => `${figures.by_status[state]} ${label}`,
  );
  const full = figures.first_emails_today >= figures.daily_limit;
  const allFull = figures.first_emails_today_all >= figures.global_cap;
  return (
    <>
      <dt>Today</dt>
      <dd>
        <span className={full ? "badge badge-warn" : undefined}>
          {figures.first_emails_today} of {figures.daily_limit} first emails (this campaign)
        </span>{" "}
        <span className={allFull ? "badge badge-warn" : undefined}>
          {figures.first_emails_today_all} of {figures.global_cap} (all campaigns)
        </span>
        <span className="cell-sub">
          No more first emails are written once either number is reached. Both count every first email written today,
          discarded ones too.
        </span>
      </dd>
      <dt>Emails</dt>
      <dd>
        <span>
          {figures.contacts} contacts{parts.length > 0 ? `; ${parts.join(", ")}` : "; no emails yet"}
        </span>{" "}
        <Link to={`/messages?campaign=${figures.campaign_id}`}>See its emails</Link>
      </dd>
    </>
  );
}
