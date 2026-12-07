import { vi } from "vitest";

export type MockResponse = { status: number; body?: unknown };
export type Handler = (init: RequestInit) => MockResponse | Promise<MockResponse>;
export type Routes = Record<string, Handler>;

export const ME = { username: "admin", csrf_token: "csrf-token-123" };
export const CONTROL_ACTIVE = { global_pause: false, global_pause_reason: null };
export const STATUS_OK = {
  version: "0.1.0",
  global_pause: false,
  worker: { last_tick_at: "2026-10-09T12:00:00+00:00", stale: false },
};
export const AUDIT_PAGE = {
  items: [
    { id: 2, at: "2026-10-09T12:01:00+00:00", actor: "user:admin", action: "auth.login", entity: "session", entity_id: "1", details: {} },
    { id: 1, at: "2026-10-09T12:00:00+00:00", actor: "cli", action: "admin.created", entity: "user", entity_id: "1", details: {} },
  ],
  total: 2,
  limit: 50,
  offset: 0,
};

const gateItem = (code: string, position: number, label: string, owner: string) => ({
  code, position, label, owner, done: false, done_at: null, note: null,
});
export const GATE = {
  items: [
    gateItem("G1", 1, "Provider usage policies read; suspension risk accepted by the owner in writing; mitigations in place (separate tenant and domain, ramp-up, one-click unsubscribe, same-day suppression)", "Owner"),
    gateItem("G2", 2, "Provider and plan bought; separate tenant or project; sending domain different from the company domain and from other ones; mailbox created; app credentials in the service environment", "Owner"),
    gateItem("G3", 3, "The company signs every email with its real postal address in the footer", "Owner"),
    gateItem("G4", 4, "SPF, DKIM and DMARC green; real test to a Gmail and an Outlook inbox; our Message-ID and List-Unsubscribe headers arrive intact", "Owner"),
    gateItem("G5", 5, "Written conclusion on the laws that apply to you: the commercial-email rules of every country you write to (for example CAN-SPAM, GDPR and ePrivacy, CASL) and the rules on messages written by AI (for example the EU AI Act); cold emails are approved by a person or by the system within its limits, and the agent that answers replies says it is one", "Owner"),
    gateItem("G6", 6, "Unsubscribe tested end to end from outside your own network: opening the link does not unsubscribe, the button does, the one-click POST does, the next send is dropped; initial suppression list loaded", "Owner"),
  ],
  complete: false,
};

export const REVIEW_ITEM = {
  id: 101,
  step_number: 1,
  status: "in_review",
  expires_on: "2026-11-02",
  company: "Brandco Accounting",
  signal_title: "Senior Accountant",
  signal_url: "https://jobs.example.com/brandco/senior-accountant",
  contact_name: "Ana Brandt",
  contact_job_title: "Controller",
  contact_source: "Company website",
  email: "ana@brandco.example.com",
  subject: "Your Senior Accountant opening",
  body: "Hi Ana,\n\nI saw the Senior Accountant role at Brandco.",
  footer_text: "Example Company LLC, 1 Example Street, Sample City. Unsubscribe: https://nod.example.com/u/token-101",
  content_hash: "a".repeat(64),
  problems: [] as string[],
  warnings: [] as string[],
  corrected: false,
  approved_by: null as string | null,
  scheduled_for: null as string | null,
  sample: false,
  kind: "cold",
  thread_text: null as string | null,
  campaign: "bookkeeping-q4" as string | null,
};
export const REVIEW_ITEM_2 = {
  ...REVIEW_ITEM,
  id: 102,
  step_number: 2,
  company: "Northwind Bookkeeping",
  signal_title: "Bookkeeper",
  signal_url: "https://jobs.example.com/northwind/bookkeeper",
  contact_name: "Ben Ortiz",
  contact_job_title: "Owner",
  contact_source: "Hunter.io",
  email: "ben@northwind.example.com",
  subject: "Following up on the Bookkeeper role",
  body: "Hi Ben,\n\nA short follow-up.",
  footer_text: "Example Company LLC, 1 Example Street, Sample City. Unsubscribe: https://nod.example.com/u/token-102",
  content_hash: "b".repeat(64),
  problems: ["The contact has no verified address."],
  warnings: ["Avoid the phrase 'just checking in'."],
};
/** The agent's answer to a prospect's reply; `thread_text` is what the prospect wrote. */
export const REVIEW_ITEM_REPLY = {
  ...REVIEW_ITEM,
  id: 103,
  step_number: 1,
  company: "Harbor Tax Group",
  signal_title: null as string | null,
  signal_url: null as string | null,
  contact_name: "Dara Quinn",
  contact_job_title: "Partner",
  contact_source: "Company website",
  email: "dara@harbor.example.com",
  subject: "Re: Your Staff Accountant opening",
  body: "Hi Dara,\n\nHappy to send two names this week.",
  content_hash: "c".repeat(64),
  kind: "reply",
  thread_text: "Thanks for writing. Can you send two names by Friday?",
};
export const REVIEW_QUEUE = {
  mode: "with_approval",
  first_today: 4,
  first_cap: 25,
  follow_ups_today: 2,
  follow_up_cap: 60,
  items: [REVIEW_ITEM, REVIEW_ITEM_2],
  summary: null as null | { sent: number; replies: number; bounces: number; sample_ids: number[] },
};

export const AUTONOMY = [
  {
    action: "send_email",
    level: "with_approval",
    clean_approvals: 37,
    needed: 50,
    proposal: false,
    proposed_at: null as string | null,
    proposal_snoozed_at: null as string | null,
    frozen: false,
    history: [
      { level: "with_approval", since: "2026-10-20T09:00:00+00:00", change_reason: "initial", changed_by: "system" },
    ],
  },
  {
    action: "classify_reply",
    level: "with_approval",
    clean_approvals: 50,
    needed: 50,
    proposal: true,
    proposed_at: "2026-11-02T09:00:00+00:00" as string | null,
    proposal_snoozed_at: null as string | null,
    frozen: false,
    history: [],
  },
  {
    action: "reply_email",
    level: "with_approval",
    clean_approvals: 12,
    needed: 50,
    proposal: false,
    frozen: false,
    history: [
      { level: "with_approval", since: "2026-10-28T09:00:00+00:00", change_reason: "owner_corrected_auto_reply", changed_by: "system" },
      { level: "with_approval", since: "2026-10-27T09:00:00+00:00", change_reason: "mailbox_paused", changed_by: "system" },
      { level: "with_approval", since: "2026-10-26T09:00:00+00:00", change_reason: "repair", changed_by: "system" },
    ],
  },
];

const LEAD_BRANDCO = "11111111-1111-4111-8111-111111111111";
const LEAD_NORTHWIND = "22222222-2222-4222-8222-222222222222";
const contactRow = (overrides: Record<string, unknown>) => ({
  contact_id: 1,
  lead_id: LEAD_BRANDCO,
  company: "Brandco Accounting",
  website: "https://brandco.example.com",
  name: "Ana Brandt",
  job_title: "Controller",
  job_level: "director",
  email: "ana@brandco.example.com",
  email_verified: true,
  source: "web",
  source_detail: "Company website",
  status: "ready",
  verification: "deliverable",
  last_message_status: "sent",
  last_message_dry_run: true,
  linkedin_url: null,
  removed_at: null,
  removed_by: null,
  ...overrides,
});
export const CONTACT_ANA = contactRow({});
export const CONTACT_CHRIS = contactRow({
  contact_id: 2,
  name: "Chris Lee",
  job_title: "Owner",
  job_level: "business_owner",
  email: "chris@brandco.example.com",
  email_verified: false,
  source: "hunter",
  source_detail: "Hunter.io",
  verification: "unverified",
  last_message_status: "scheduled",
  last_message_dry_run: false,
});
export const CONTACT_PENDING = contactRow({
  contact_id: 3,
  lead_id: LEAD_NORTHWIND,
  company: "Northwind Bookkeeping",
  website: null,
  name: null,
  job_title: null,
  job_level: null,
  email: null,
  email_verified: false,
  source: null,
  source_detail: null,
  status: "awaiting_person",
  verification: "unverified",
  last_message_status: null,
  last_message_dry_run: false,
});
export const CONTACTS_PAGE = {
  items: [CONTACT_ANA, CONTACT_CHRIS, CONTACT_PENDING],
  total: 3,
  limit: 50,
  offset: 0,
};
/** A contact whose domain accepts any address: it waits for the owner. */
export const CONTACT_DOUBTFUL = contactRow({
  contact_id: 5,
  name: "Eli Park",
  job_title: "Owner",
  job_level: "business_owner",
  email: "eli@brandco.example.com",
  email_verified: false,
  status: "risky",
  verification: "accept_all",
  last_message_status: null,
  last_message_dry_run: false,
});
export const DOUBTFUL_PAGE = { items: [CONTACT_DOUBTFUL], total: 1, limit: 50, offset: 0 };
/** A contact the owner removed: out of the list, shown only under "Show removed". */
export const CONTACT_REMOVED = contactRow({
  contact_id: 6,
  name: "Rob Stone",
  email: "rob@brandco.example.com",
  status: "rejected",
  last_message_status: "discarded",
  last_message_dry_run: false,
  removed_at: "2026-11-14T16:30:00+00:00",
  removed_by: "user:admin",
});
export const REMOVED_PAGE = { items: [CONTACT_REMOVED], total: 1, limit: 50, offset: 0 };
export { LEAD_NORTHWIND };

export const MAILBOX = {
  id: 7,
  address: "sales@sender.example.com",
  display_name: "Sample Sender",
  domain: "sender.example.com",
  provider: "samplemail",
  timezone: "America/Chicago",
  daily_limit: 30,
  spacing_minutes: 5,
  send_mode: "dry_run",
  ramp_start: "2026-10-20",
  last_read_at: null as string | null,
  reads_sent_folder: false,
  status: {
    sent_today: 4,
    cap_today: 12,
    ramping: true,
    send_status: "ok",
    read_status: "not_connected",
    pause_reason: null as string | null,
    send_mode: "dry_run",
  },
  mode_changed: null as { at: string; actor: string; from_mode: string | null; to_mode: string | null } | null,
};

export const UNCERTAIN_SENT = {
  id: 31,
  contact_name: "Ana Brandt",
  company: "Brandco Accounting",
  subject: "Your Senior Accountant opening",
  scheduled_for: "2026-11-02T15:00:00+00:00",
  updated_at: "2026-11-02T15:01:00+00:00",
  kind: "cold",
};
export const UNCERTAIN_REPLY = {
  ...UNCERTAIN_SENT,
  id: 32,
  contact_name: "Dara Quinn",
  company: "Harbor Tax Group",
  subject: "Re: Your Staff Accountant opening",
  kind: "reply",
};

export const REPLY_HARBOR = {
  id: 61,
  contact_id: 5,
  company: "Harbor Tax Group",
  contact_name: "Dara Quinn",
  classification: "interested",
  received_at: "2026-11-02T14:00:00+00:00",
  handled_at: null as string | null,
  handled_by: null as string | null,
  body: "Thanks for writing. Can you call me on Thursday?",
};

export const CAMPAIGN = {
  id: 3,
  name: "bookkeeping-q4",
  playbook: "outreach-us",
  segment: "bookkeeping",
  mailbox_id: 7,
  window_start: "08:00:00",
  window_end: "17:00:00",
  weekdays: [1, 2, 3, 4, 5],
  default_timezone: "America/Chicago",
  daily_limit: 25,
  target_title: "Owner",
  signature: "Sam",
  offer: "We set up booking software for restaurants.",
  proof: null,
  language: "en",
  status: "active",
  created_at: "2026-10-21T09:00:00+00:00",
};

export const FOOTER_V1 = {
  version: 1,
  company: "Sample Media LLC",
  postal_address: "1 Example Street, Sample City",
  body: "{company}, {postal_address}. Unsubscribe: {unsubscribe_url}",
  effective_from: "2026-10-20T09:00:00+00:00",
  created_at: "2026-10-20T09:00:00+00:00",
};

export const SUPPRESSION_PAGE = {
  items: [
    { id: 1, kind: "domain", value: "blocked.example.com", reason: "manual", source: "owner", created_at: "2026-10-21T09:00:00+00:00" },
    { id: 2, kind: "email", value: "gone@brandco.example.com", reason: "unsubscribed", source: null, created_at: "2026-10-22T09:00:00+00:00" },
  ],
  total: 2,
  limit: 50,
  offset: 0,
};

export const RESULTS = {
  rows: [
    { segment: "bookkeeping", variant: "A", step_number: 1, sent: 40, delivered: 38, replies: 5, meetings: 2, delivery_rate: 0.95, reply_rate: 0.125, meeting_rate: 0.05 },
    { segment: null, variant: "B", step_number: 2, sent: 30, delivered: 27, replies: 1, meetings: 0, delivery_rate: 0.9, reply_rate: 0.0333, meeting_rate: 0 },
  ],
  cost_usd_total: 12.5,
  cost_per_lead: 0.25,
  cost_complete: true,
};

export const LESSONS = [
  { id: 1, playbook: "outreach-bookkeeping", kind: "cold", source: "redo", body: "Open with the missing hire, not with us.", message_id: 11, active: true, created_at: "2026-11-02T09:00:00Z", created_by: "user:admin" },
  { id: 2, playbook: "outreach-bookkeeping", kind: "reply", source: "manual", body: "Answer the price question in one line.", message_id: null, active: false, created_at: "2026-11-03T09:00:00Z", created_by: "user:admin" },
  { id: 3, playbook: "outreach-dental", kind: "cold", source: "reject", body: "Skip the greeting about the weather.", message_id: 12, active: true, created_at: "2026-11-04T09:00:00Z", created_by: "user:admin" },
  { id: 4, playbook: "outreach-dental", kind: "reply", source: "manual", body: "Offer two meeting slots, never more.", message_id: null, active: true, created_at: "2026-11-05T09:00:00Z", created_by: "user:admin" },
];

/** Responses every screen needs. Tests override single routes. Grows as screens are added. */
export const CAMPAIGN_FIGURES = {
  campaign_id: 3,
  contacts: 12,
  by_status: { in_review: 2, scheduled: 1, sent: 7, bounced: 1, discarded: 3 } as Record<string, number>,
  first_emails_today: 4,
  daily_limit: 25,
  first_emails_today_all: 9,
  global_cap: 25,
};

const messageRow = (fields: Record<string, unknown>) => ({
  id: 8,
  campaign_id: 3,
  campaign: "bookkeeping-q4",
  mailbox_id: 7,
  mailbox: "sales@sender.example.com",
  contact_id: 1,
  company: "Brandco Accounting",
  contact_name: "Ana Brandt",
  email: "ana@brandco.example.com",
  step_number: 2,
  kind: "cold",
  status: "scheduled",
  reason: null as string | null,
  approved_by: "owner" as string | null,
  approved_at: "2026-11-15T09:00:00+00:00" as string | null,
  scheduled_for: "2026-11-16T15:00:00+00:00" as string | null,
  sent_at: null as string | null,
  dry_run: null as boolean | null,
  subject: "Following up",
  updated_at: "2026-11-15T09:00:00+00:00",
  ...fields,
});
export const MESSAGE_SCHEDULED = messageRow({});
export const MESSAGE_SENT_DRY = messageRow({
  id: 7,
  step_number: 1,
  status: "sent",
  scheduled_for: "2026-11-14T15:00:00+00:00",
  sent_at: "2026-11-14T15:00:30+00:00",
  dry_run: true,
});
export const MESSAGE_BOUNCED = messageRow({
  id: 5,
  step_number: 1,
  company: "Northwind Bookkeeping",
  status: "bounced",
  reason: "550",
  scheduled_for: null,
  sent_at: "2026-11-13T15:00:30+00:00",
  dry_run: false,
});
export const MESSAGES_PAGE = {
  items: [MESSAGE_SCHEDULED, MESSAGE_SENT_DRY, MESSAGE_BOUNCED],
  total: 3,
  limit: 50,
  offset: 0,
};

/** A sheet of leads the owner uploaded, and what the preview of another one says. */
export const IMPORT_SHEET = {
  id: 4,
  campaign_id: 3,
  campaign_name: "bookkeeping-q4",
  filename: "mis leads.xlsx",
  sheet_rows: 9,
  saved_rows: 7,
  created_by: "user:admin",
  created_at: "2026-11-14T15:00:00+00:00",
  row_states: {
    lead_created: 3,
    contact_ready: 1,
    already_a_lead: 2,
    discarded: 1,
  },
};
const importRow = (overrides: Record<string, unknown>) => ({
  id: 31,
  sheet_row: 2,
  company: "Northwind Tax",
  us_state: "TX",
  link: "https://jobs.example.com/northwind/1",
  person: null,
  email: null,
  status: "lead_created",
  detail: null,
  contact_result: null,
  ...overrides,
});
export const IMPORT_ROWS = [
  importRow({}),
  importRow({
    id: 32,
    sheet_row: 3,
    company: "Lago Tax",
    status: "discarded",
    detail: "hard_bounce",
    person: "Cy Lago",
    email: "cy@lago.example.com",
  }),
  importRow({
    id: 33,
    sheet_row: 4,
    company: "Acme CPAs",
    status: "contact_ready",
    person: "Ana Brandt",
    email: "ana@acme.example.com",
    contact_result: "ready",
  }),
  importRow({
    id: 34,
    sheet_row: 5,
    company: "Blocked Co",
    status: "lead_created",
    person: "Bo Lin",
    email: "bo@blocked.example.com",
    contact_result: "suppressed",
  }),
];
const previewRow = (sheetRow: number, company: string, detail: string | null = null) => ({
  sheet_row: sheetRow,
  company,
  us_state: "TX",
  link: `https://jobs.example.com/${sheetRow}`,
  person: null,
  email: null,
  detail,
});
export const IMPORT_PREVIEW = {
  filename: "leads.csv",
  campaign_id: 3,
  campaign_name: "bookkeeping-q4",
  row_count: 5,
  entering: 2,
  groups: [
    { verdict: "new_lead", count: 2, rows: [previewRow(2, "Northwind Tax"), previewRow(3, "Acme CPAs")] },
    { verdict: "already_a_lead", count: 1, rows: [previewRow(4, "Brandco Accounting", "discarded: hard_bounce")] },
    { verdict: "no_link", count: 1, rows: [{ ...previewRow(5, "No Link Co"), link: null }] },
    { verdict: "a_new_verdict", count: 1, rows: [previewRow(6, "Odd Co")] },
  ],
};

export const LIVE_CHECKS = [
  { code: "unsubscribe_link", status: "ok", text: "The unsubscribe link is https on the public address." },
  { code: "gate", status: "warning", text: "Gates G1-G6 are not all ticked: live mail goes only to the test addresses." },
  { code: "provider", status: "missing", text: "No mail provider is set: NOD_MAIL_PROVIDER is none." },
];

export const DEFAULT_ROUTES: Routes = {
  "GET /api/auth/me": () => ({ status: 200, body: ME }),
  "GET /api/control": () => ({ status: 200, body: CONTROL_ACTIVE }),
  "GET /api/system/status": () => ({ status: 200, body: STATUS_OK }),
  "GET /api/system/jobs": () => ({ status: 200, body: [] }),
  "GET /api/audit?limit=50&offset=0": () => ({ status: 200, body: AUDIT_PAGE }),
  "GET /api/gate": () => ({ status: 200, body: GATE }),
  "GET /api/review": () => ({ status: 200, body: REVIEW_QUEUE }),
  "GET /api/autonomy": () => ({ status: 200, body: AUTONOMY }),
  "GET /api/lessons": () => ({ status: 200, body: LESSONS }),
  "GET /api/contacts?limit=50&offset=0": () => ({ status: 200, body: CONTACTS_PAGE }),
  "GET /api/campaigns": () => ({ status: 200, body: [CAMPAIGN] }),
  "GET /api/mailboxes": () => ({ status: 200, body: [MAILBOX] }),
  "GET /api/mailboxes/7/uncertain": () => ({ status: 200, body: [] }),
  "GET /api/mailboxes/7/live-check": () => ({ status: 200, body: LIVE_CHECKS }),
  "GET /api/imports": () => ({ status: 200, body: [] }),
  "GET /api/replies?unattended=1": () => ({ status: 200, body: [] }),
  "GET /api/footers": () => ({ status: 200, body: [FOOTER_V1] }),
  "GET /api/suppression?limit=50&offset=0": () => ({ status: 200, body: SUPPRESSION_PAGE }),
  "GET /api/results": () => ({ status: 200, body: RESULTS }),
  "GET /api/campaigns/figures": () => ({ status: 200, body: [CAMPAIGN_FIGURES] }),
  "GET /api/footers/address": () => ({ status: 200, body: { address: "100 Main Street, Miami, FL 33101", valid: true } }),
  "GET /api/messages?limit=50&offset=0": () => ({ status: 200, body: MESSAGES_PAGE }),
};

export function mockApi(routes: Routes, { defaults = true }: { defaults?: boolean } = {}) {
  const table: Routes = defaults ? { ...DEFAULT_ROUTES, ...routes } : routes;
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const method = (init.method ?? "GET").toUpperCase();
    const url = typeof input === "string" ? input : input.toString();
    const handler = table[`${method} ${url}`];
    if (!handler) throw new Error(`Unexpected request: ${method} ${url}`);
    const { status, body } = await handler(init);
    const payload = body === undefined || status === 204 ? null : JSON.stringify(body);
    return new Response(payload, { status, headers: { "Content-Type": "application/json" } });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

export function csrfHeaderOf(call: unknown[]): string | null {
  const init = call[1] as RequestInit | undefined;
  return new Headers(init?.headers).get("X-CSRF-Token");
}

/** The JSON body a recorded call sent. */
export function bodyOf(call: unknown[]): unknown {
  const init = call[1] as RequestInit | undefined;
  return init?.body === undefined ? undefined : JSON.parse(String(init.body));
}

/** The recorded calls to one endpoint, in order. */
export function callsTo(fetchMock: { mock: { calls: unknown[][] } }, method: string, url: string): unknown[][] {
  return fetchMock.mock.calls.filter(
    (call) => call[0] === url && String((call[1] as RequestInit | undefined)?.method ?? "GET").toUpperCase() === method,
  );
}
