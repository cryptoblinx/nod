import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { CONTACTS_PAGE, CONTACT_ANA, CONTACT_DOUBTFUL, DOUBTFUL_PAGE, LEAD_NORTHWIND, bodyOf, callsTo, mockApi } from "./fetchMock";
import { renderApp } from "./utils";

const companyOf = (name: string) => screen.findByRole("region", { name });

/** One paste instead of a keystroke per character keeps these long forms quick when the suite runs in parallel. */
async function fill(user: ReturnType<typeof userEvent.setup>, label: string, value: string) {
  await user.click(screen.getByLabelText(label));
  await user.paste(value);
}

async function openAddForm(user: ReturnType<typeof userEvent.setup>) {
  const northwind = await companyOf("Northwind Bookkeeping");
  await user.click(within(northwind).getByRole("button", { name: "Add decision-maker" }));
  return northwind;
}

test("contacts are grouped by company and a refused manual add shows why", async () => {
  const fetchMock = mockApi({
    [`POST /api/leads/${LEAD_NORTHWIND}/contacts`]: () => ({
      status: 422,
      body: { detail: "That address belongs to a generic mailbox, not a decision-maker." },
    }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/contacts");

  const brandco = await companyOf("Brandco Accounting");
  expect(within(brandco).getByText("Ana Brandt")).toBeInTheDocument();
  expect(within(brandco).getByText("Chris Lee")).toBeInTheDocument();
  expect(within(brandco).getByText("Controller")).toBeInTheDocument();
  expect(within(brandco).getByText("Company website")).toBeInTheDocument();
  expect(within(brandco).getAllByText("verified")).toHaveLength(1);
  expect(within(brandco).getByText("Sent (dry-run)")).toBeInTheDocument();
  expect(within(brandco).getByText("Scheduled")).toBeInTheDocument();
  expect(within(brandco).queryByRole("button", { name: "Add decision-maker" })).not.toBeInTheDocument();

  const northwind = await openAddForm(user);
  expect(within(northwind).getByText("No message")).toBeInTheDocument();
  await fill(user, "Name", "Dana Wu");
  await fill(user, "Role", "Owner");
  await user.selectOptions(screen.getByLabelText("Level"), "business_owner");
  await fill(user, "Email", "info@northwind.example.com");
  await fill(user, "Where it comes from", "Her own site, about page");
  await user.click(screen.getByRole("button", { name: "Add contact" }));

  expect(await screen.findByRole("alert")).toHaveTextContent(
    "That address belongs to a generic mailbox, not a decision-maker.",
  );
  const calls = callsTo(fetchMock, "POST", `/api/leads/${LEAD_NORTHWIND}/contacts`);
  expect(calls).toHaveLength(1);
  expect(bodyOf(calls[0])).toEqual({
    name: "Dana Wu",
    job_title: "Owner",
    job_level: "business_owner",
    email: "info@northwind.example.com",
    source_detail: "Her own site, about page",
  });
});

test("an accepted manual add closes the form and reads the list again", async () => {
  const fetchMock = mockApi({
    [`POST /api/leads/${LEAD_NORTHWIND}/contacts`]: () => ({
      status: 201,
      body: { ...CONTACT_ANA, contact_id: 9, lead_id: LEAD_NORTHWIND },
    }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/contacts");
  await openAddForm(user);
  await fill(user, "Name", "Dana Wu");
  await fill(user, "Email", "dana@northwind.example.com");
  await fill(user, "Where it comes from", "About page");
  await fill(user, "LinkedIn URL (optional)", "https://linkedin.example.com/in/dana");
  await user.click(screen.getByRole("button", { name: "Add contact" }));

  await waitFor(() => expect(screen.queryByLabelText("Name")).not.toBeInTheDocument());
  const [call] = callsTo(fetchMock, "POST", `/api/leads/${LEAD_NORTHWIND}/contacts`);
  expect(bodyOf(call)).toEqual({
    name: "Dana Wu",
    email: "dana@northwind.example.com",
    source_detail: "About page",
    linkedin_url: "https://linkedin.example.com/in/dana",
  });
  await waitFor(() => expect(callsTo(fetchMock, "GET", "/api/contacts?limit=50&offset=0").length).toBeGreaterThan(1));
});

test("every message state has its own label", async () => {
  const states: [string | null, boolean, string][] = [
    ["sent", true, "Sent (dry-run)"],
    ["sent", false, "Sent"],
    ["scheduled", false, "Scheduled"],
    ["in_review", false, "In review"],
    ["draft", false, "Draft"],
    ["discarded", false, "Discarded"],
    ["bounced", false, "Bounced"],
    ["uncertain", false, "Uncertain"],
    [null, false, "No message"],
  ];
  mockApi({
    "GET /api/contacts?limit=50&offset=0": () => ({
      status: 200,
      body: {
        ...CONTACTS_PAGE,
        total: states.length,
        items: states.map(([messageState, dry], index) => ({
          ...CONTACT_ANA,
          contact_id: 100 + index,
          name: `Person ${index}`,
          last_message_status: messageState,
          last_message_dry_run: dry,
        })),
      },
    }),
  });
  renderApp("/contacts");
  await screen.findByText("Person 0");
  states.forEach(([, , label], index) => {
    const row = screen.getByText(`Person ${index}`).closest("tr");
    expect(row).not.toBeNull();
    expect(within(row as HTMLElement).getByText(label, { exact: true })).toBeInTheDocument();
  });
});

test("every contact shows how far its address was checked", async () => {
  mockApi({});
  renderApp("/contacts");
  const brandco = await companyOf("Brandco Accounting");
  expect(within(brandco).getByText("Deliverable")).toBeInTheDocument();
  expect(within(brandco).getByText("Not verified")).toBeInTheDocument();
});

test("a doubtful contact can be accepted", async () => {
  let accepted = false;
  const fetchMock = mockApi({
    "GET /api/contacts?limit=50&offset=0&status=risky": () => ({
      status: 200,
      body: accepted ? { ...DOUBTFUL_PAGE, items: [], total: 0 } : DOUBTFUL_PAGE,
    }),
    "POST /api/contacts/5/accept-doubtful": () => {
      accepted = true;
      return { status: 200, body: { ...CONTACT_DOUBTFUL, status: "ready" } };
    },
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/contacts");
  await companyOf("Brandco Accounting");
  expect(screen.queryByRole("button", { name: "Accept" })).not.toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Doubtful" }));
  await screen.findByText("Eli Park");
  const brandco = await companyOf("Brandco Accounting");
  expect(within(brandco).getByText("Catch-all")).toBeInTheDocument();

  await user.click(within(brandco).getByRole("button", { name: "Accept" }));
  const group = within(brandco).getByRole("group", { name: "Confirm accept" });
  expect(group).toHaveTextContent("The address is catch-all: the server accepts anything. Accept anyway?");
  expect(within(group).getByRole("button", { name: "Yes, accept" })).toHaveFocus();
  await user.click(within(group).getByRole("button", { name: "Cancel" }));
  expect(callsTo(fetchMock, "POST", "/api/contacts/5/accept-doubtful")).toHaveLength(0);

  await user.click(within(brandco).getByRole("button", { name: "Accept" }));
  await user.click(within(brandco).getByRole("button", { name: "Yes, accept" }));
  await waitFor(() => expect(callsTo(fetchMock, "POST", "/api/contacts/5/accept-doubtful")).toHaveLength(1));
  expect(bodyOf(callsTo(fetchMock, "POST", "/api/contacts/5/accept-doubtful")[0])).toBeUndefined();
  expect(await screen.findByText("No doubtful contacts.")).toBeInTheDocument();
});

test("a refused accept shows why", async () => {
  mockApi({
    "GET /api/contacts?limit=50&offset=0&status=risky": () => ({ status: 200, body: DOUBTFUL_PAGE }),
    "POST /api/contacts/5/accept-doubtful": () => ({
      status: 409,
      body: { detail: "This contact is not doubtful." },
    }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/contacts");
  await user.click(await screen.findByRole("button", { name: "Doubtful" }));
  await user.click(await screen.findByRole("button", { name: "Accept" }));
  await user.click(screen.getByRole("button", { name: "Yes, accept" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("This contact is not doubtful.");
});
