import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import {
  CAMPAIGN,
  CAMPAIGN_FIGURES,
  CONTACT_ANA,
  CONTACTS_PAGE,
  MAILBOX,
  bodyOf,
  callsTo,
  mockApi,
} from "./fetchMock";
import { renderApp } from "./utils";

// What was saved can be corrected.

const companyBlock = (name: string) => screen.findByRole("region", { name });

/** Ana with a draft still in review, so she can be edited. */
const ANA_IN_REVIEW = { ...CONTACT_ANA, last_message_status: "in_review", linkedin_url: "https://linkedin.com/in/ana" };
const contactsWith = (items: unknown[]) => ({
  "GET /api/contacts?limit=50&offset=0": () => ({
    status: 200,
    body: { ...CONTACTS_PAGE, items, total: items.length },
  }),
});

// --- contacts -----------------------------------------------------------------------------------

test("a contact whose email has not been approved can be edited, starting from what is saved", async () => {
  const fetchMock = mockApi({
    ...contactsWith([ANA_IN_REVIEW]),
    "PATCH /api/contacts/1": () => ({ status: 200, body: { ...ANA_IN_REVIEW, email: "ana.brandt@brandco.example.com" } }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/contacts");
  const block = await companyBlock("Brandco Accounting");
  await user.click(within(block).getByRole("button", { name: "Edit Ana Brandt" }));
  const form = within(block).getByRole("form", { name: "Edit contact" });
  expect(within(form).getByLabelText("Email")).toHaveValue("ana@brandco.example.com");
  expect(within(form).getByLabelText("LinkedIn URL (optional)")).toHaveValue("https://linkedin.com/in/ana");
  await user.clear(within(form).getByLabelText("Email"));
  await user.type(within(form).getByLabelText("Email"), "ana.brandt@brandco.example.com");
  await user.click(within(form).getByRole("button", { name: "Save contact" }));

  await waitFor(() => expect(callsTo(fetchMock, "PATCH", "/api/contacts/1")).toHaveLength(1));
  expect(bodyOf(callsTo(fetchMock, "PATCH", "/api/contacts/1")[0])).toEqual({
    name: "Ana Brandt",
    job_title: "Controller",
    job_level: "director",
    email: "ana.brandt@brandco.example.com",
    source_detail: "Company website",
    linkedin_url: "https://linkedin.com/in/ana",
  });
  await waitFor(() => expect(within(block).queryByRole("form", { name: "Edit contact" })).not.toBeInTheDocument());
});

test("a contact with an email already sent offers no Edit, and a refused edit shows why", async () => {
  mockApi({
    ...contactsWith([CONTACT_ANA, { ...ANA_IN_REVIEW, contact_id: 2, name: "Chris Lee" }]),
    "PATCH /api/contacts/2": () => ({
      status: 409,
      body: { detail: "This contact already has an email approved or sent." },
    }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/contacts");
  const block = await companyBlock("Brandco Accounting");
  expect(within(block).queryByRole("button", { name: "Edit Ana Brandt" })).not.toBeInTheDocument();
  await user.click(within(block).getByRole("button", { name: "Edit Chris Lee" }));
  await user.click(within(block).getByRole("button", { name: "Save contact" }));
  expect(await within(block).findByRole("alert")).toHaveTextContent("approved or sent");
});

test("a contact is removed only after a confirmation", async () => {
  const fetchMock = mockApi({
    ...contactsWith([CONTACT_ANA]),
    "POST /api/contacts/1/reject": () => ({ status: 200, body: { ...CONTACT_ANA, status: "rejected" } }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/contacts");
  const block = await companyBlock("Brandco Accounting");
  await user.click(within(block).getByRole("button", { name: "Remove Ana Brandt" }));
  expect(callsTo(fetchMock, "POST", "/api/contacts/1/reject")).toHaveLength(0);
  const confirm = within(block).getByRole("group", { name: "Confirm remove of Ana Brandt" });
  expect(confirm).toHaveTextContent("any email to them that has not left is discarded");
  await user.click(within(confirm).getByRole("button", { name: "Yes, remove" }));
  await waitFor(() => expect(callsTo(fetchMock, "POST", "/api/contacts/1/reject")).toHaveLength(1));
});

test("a removed contact offers neither Edit nor Remove", async () => {
  mockApi(contactsWith([{ ...ANA_IN_REVIEW, status: "rejected" }]));
  renderApp("/contacts");
  const block = await companyBlock("Brandco Accounting");
  expect(within(block).getByText("Removed")).toBeInTheDocument();
  expect(within(block).queryByRole("button", { name: /Edit|Remove/ })).not.toBeInTheDocument();
});

test("another contact can be added to a company that already has one", async () => {
  const fetchMock = mockApi({
    ...contactsWith([CONTACT_ANA]),
    [`POST /api/leads/${CONTACT_ANA.lead_id}/contacts`]: () => ({ status: 201, body: CONTACT_ANA }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/contacts");
  const block = await companyBlock("Brandco Accounting");
  await user.click(within(block).getByRole("button", { name: "Add another contact" }));
  const form = within(block).getByRole("form", { name: "Add contact" });
  await user.type(within(form).getByLabelText("Name"), "Sam Ortiz");
  await user.type(within(form).getByLabelText("Email"), "sam@brandco.example.com");
  await user.type(within(form).getByLabelText("Where it comes from"), "Met at a conference");
  await user.click(within(form).getByRole("button", { name: "Add contact" }));
  await waitFor(() => expect(callsTo(fetchMock, "POST", `/api/leads/${CONTACT_ANA.lead_id}/contacts`)).toHaveLength(1));
});

// --- campaigns ----------------------------------------------------------------------------------

const OTHER_MAILBOX = { ...MAILBOX, id: 8, address: "other@sender.example.com" };

test("a campaign with no emails can change its mailbox and voice, and only changes are sent", async () => {
  const fetchMock = mockApi({
    "GET /api/mailboxes": () => ({ status: 200, body: [MAILBOX, OTHER_MAILBOX] }),
    "GET /api/campaigns/figures": () => ({
      status: 200,
      body: [{ ...CAMPAIGN_FIGURES, by_status: { discarded: 2 } }],
    }),
    "PATCH /api/campaigns/3": (init) => ({ status: 200, body: { ...CAMPAIGN, ...JSON.parse(String(init.body)) } }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/campaigns");
  const block = await companyBlock("bookkeeping-q4");
  await user.click(within(block).getByRole("button", { name: "Edit campaign" }));
  const form = within(block).getByRole("form", { name: "Edit bookkeeping-q4" });
  const who = within(form).getByRole("group", { name: "Who sends and how" });
  expect(who).toBeEnabled();
  await user.selectOptions(within(who).getByLabelText("Mailbox"), "8");
  await user.selectOptions(within(who).getByLabelText("Language"), "es");
  await user.clear(within(who).getByLabelText("Signature"));
  await user.click(within(form).getByRole("button", { name: "Save campaign" }));

  await waitFor(() => expect(callsTo(fetchMock, "PATCH", "/api/campaigns/3")).toHaveLength(1));
  expect(bodyOf(callsTo(fetchMock, "PATCH", "/api/campaigns/3")[0])).toEqual({
    window_start: "08:00",
    window_end: "17:00",
    weekdays: [1, 2, 3, 4, 5],
    default_timezone: "America/Chicago",
    daily_limit: 25,
    mailbox_id: 8,
    language: "es",
    signature: null,
  });
});

test("a campaign with emails keeps its mailbox and voice locked and says why", async () => {
  mockApi({});
  const user = userEvent.setup({ delay: null });
  renderApp("/campaigns");
  const block = await companyBlock("bookkeeping-q4");
  await within(block).findByText(/first emails \(this campaign\)/);
  await user.click(within(block).getByRole("button", { name: "Edit campaign" }));
  const who = within(block).getByRole("group", { name: "Who sends and how" });
  expect(who).toBeDisabled();
  expect(within(who).getByText(/already has emails/)).toBeInTheDocument();
});
