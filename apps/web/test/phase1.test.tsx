import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { UNDO_MS } from "../src/pages/review/ApprovedNotice";
import {
  CAMPAIGN_FIGURES,
  MAILBOX,
  MESSAGE_SCHEDULED,
  MESSAGES_PAGE,
  REVIEW_ITEM,
  REVIEW_QUEUE,
  type Routes,
  bodyOf,
  callsTo,
  mockApi,
} from "./fetchMock";
import { renderApp } from "./utils";

// No more SQL to know what happened to an email.

afterEach(() => {
  vi.useRealTimers();
});

const rowOf = async (id: number) => {
  const table = await screen.findByRole("table", { name: "Messages" });
  const cell = within(table).getByText(`#${id}`);
  return cell.closest("tr") as HTMLElement;
};

// --- Messages -------------------------------------------------------------------------------------

test("Messages lists every email with its campaign, state and time", async () => {
  mockApi({});
  renderApp("/messages");
  const scheduled = await rowOf(8);
  expect(within(scheduled).getByText("Brandco Accounting")).toBeInTheDocument();
  expect(within(scheduled).getByText(/ana@brandco\.example\.com/)).toBeInTheDocument();
  expect(within(scheduled).getByText("bookkeeping-q4")).toBeInTheDocument();
  expect(within(scheduled).getByText("Follow-up 2")).toBeInTheDocument();
  expect(within(scheduled).getByText("Scheduled")).toBeInTheDocument();
  expect(within(scheduled).getByText(/^Leaves /)).toBeInTheDocument();

  const dry = await rowOf(7);
  expect(within(dry).getByText("Sent (dry run, nothing left)")).toBeInTheDocument();
  expect(within(dry).queryByRole("button")).not.toBeInTheDocument();

  const bounced = await rowOf(5);
  expect(within(bounced).getByText("Bounced")).toBeInTheDocument();
  expect(within(bounced).getByText("550")).toBeInTheDocument();
});

test("the state filter asks the server for that state only, from the first page", async () => {
  const fetchMock = mockApi({
    "GET /api/messages?limit=50&offset=0&status=bounced": () => ({
      status: 200,
      body: { ...MESSAGES_PAGE, items: [MESSAGES_PAGE.items[2]], total: 1 },
    }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/messages");
  await rowOf(8);
  await user.selectOptions(screen.getByLabelText("State"), "bounced");
  await waitFor(() =>
    expect(callsTo(fetchMock, "GET", "/api/messages?limit=50&offset=0&status=bounced")).toHaveLength(1),
  );
  await waitFor(() => expect(screen.queryByText("#8")).not.toBeInTheDocument());
});

test("a campaign link opens Messages already filtered to it", async () => {
  const fetchMock = mockApi({
    "GET /api/messages?limit=50&offset=0&campaign_id=3": () => ({ status: 200, body: MESSAGES_PAGE }),
  });
  renderApp("/messages?campaign=3");
  await rowOf(8);
  expect(callsTo(fetchMock, "GET", "/api/messages?limit=50&offset=0&campaign_id=3")).toHaveLength(1);
});

test("a scheduled email is cancelled only after a confirmation", async () => {
  const fetchMock = mockApi({
    "POST /api/messages/8/discard": () => ({ status: 200, body: { ...REVIEW_ITEM, id: 8, status: "discarded" } }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/messages");
  const row = await rowOf(8);
  await user.click(within(row).getByRole("button", { name: "Cancel email 8" }));
  expect(callsTo(fetchMock, "POST", "/api/messages/8/discard")).toHaveLength(0);
  await user.click(within(row).getByRole("button", { name: "Yes, cancel it" }));
  await waitFor(() => expect(callsTo(fetchMock, "POST", "/api/messages/8/discard")).toHaveLength(1));
});

test("an email Alex approved goes back to Review, and a refusal is shown", async () => {
  let refuse = true;
  const fetchMock = mockApi({
    "POST /api/messages/8/unapprove": () =>
      refuse
        ? { status: 409, body: { detail: "Only an email you approved yourself can go back to review." } }
        : { status: 200, body: { ...REVIEW_ITEM, id: 8 } },
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/messages");
  const row = await rowOf(8);
  await user.click(within(row).getByRole("button", { name: "Back to Review: email 8" }));
  await user.click(within(row).getByRole("button", { name: "Yes, back to Review" }));
  expect(await within(row).findByRole("alert")).toHaveTextContent("Only an email you approved yourself");

  refuse = false;
  await user.click(within(row).getByRole("button", { name: "Back to Review: email 8" }));
  await user.click(within(row).getByRole("button", { name: "Yes, back to Review" }));
  await waitFor(() => expect(callsTo(fetchMock, "POST", "/api/messages/8/unapprove")).toHaveLength(2));
});

test("an auto-approved email offers Cancel but not Back to Review", async () => {
  mockApi({
    "GET /api/messages?limit=50&offset=0": () => ({
      status: 200,
      body: { ...MESSAGES_PAGE, items: [{ ...MESSAGE_SCHEDULED, approved_by: "auto" }], total: 1 },
    }),
  });
  renderApp("/messages");
  const row = await rowOf(8);
  expect(within(row).getByRole("button", { name: "Cancel email 8" })).toBeInTheDocument();
  expect(within(row).queryByRole("button", { name: /Back to Review/ })).not.toBeInTheDocument();
});

// --- Review -------------------------------------------------------------------------------------

test("a review card shows its number and campaign", async () => {
  mockApi({});
  renderApp("/review");
  const card = await screen.findByRole("article", { name: /Brandco Accounting/ });
  expect(within(card).getByText("#101 · bookkeeping-q4")).toBeInTheDocument();
});

function queueAfterApproval(): Routes {
  let approved = false;
  return {
    "GET /api/review": () => ({
      status: 200,
      body: approved ? { ...REVIEW_QUEUE, items: REVIEW_QUEUE.items.filter((i) => i.id !== 101) } : REVIEW_QUEUE,
    }),
    "POST /api/messages/101/approve": () => {
      approved = true;
      return {
        status: 200,
        body: { ...REVIEW_ITEM, status: "scheduled", approved_by: "owner", scheduled_for: "2026-11-16T15:00:00+00:00" },
      };
    },
    "POST /api/messages/101/unapprove": () => {
      approved = false;
      return { status: 200, body: REVIEW_ITEM };
    },
  };
}

test("approving shows the email with Undo, and Undo sends it back", async () => {
  const fetchMock = mockApi(queueAfterApproval());
  const user = userEvent.setup({ delay: null });
  renderApp("/review");
  await screen.findByRole("article", { name: /Brandco Accounting/ });
  await user.keyboard("a");

  const notice = await screen.findByRole("status", { name: "Approved" });
  expect(notice).toHaveTextContent(/Approved #101 Brandco Accounting, leaves /);
  await user.click(within(notice).getByRole("button", { name: "Undo" }));

  await waitFor(() => expect(callsTo(fetchMock, "POST", "/api/messages/101/unapprove")).toHaveLength(1));
  await waitFor(() => expect(screen.queryByRole("status", { name: "Approved" })).not.toBeInTheDocument());
  expect(await screen.findByRole("article", { name: /Brandco Accounting/ })).toBeInTheDocument();
});

test("the Undo notice goes away on its own", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  mockApi(queueAfterApproval());
  const user = userEvent.setup({ delay: null, advanceTimers: vi.advanceTimersByTime });
  renderApp("/review");
  await screen.findByRole("article", { name: /Brandco Accounting/ });
  await user.keyboard("a");
  await screen.findByRole("status", { name: "Approved" });
  await act(async () => {
    vi.advanceTimersByTime(UNDO_MS + 100);
  });
  expect(screen.queryByRole("status", { name: "Approved" })).not.toBeInTheDocument();
});

// --- Mailboxes ----------------------------------------------------------------------------------

test("a mailbox says what its mode means and who changed it last", async () => {
  mockApi({
    "GET /api/mailboxes": () => ({
      status: 200,
      body: [
        {
          ...MAILBOX,
          send_mode: "disabled",
          mode_changed: { at: "2026-11-15T10:42:00+00:00", actor: "user:owner", from_mode: "dry_run", to_mode: "disabled" },
        },
      ],
    }),
  });
  renderApp("/mailboxes");
  const block = await screen.findByRole("region", { name: MAILBOX.address });
  expect(within(block).getByText(/^Disabled: nothing is sent/)).toBeInTheDocument();
  expect(within(block).getByText(/Changed by user:owner on .*, from dry_run to disabled\./)).toBeInTheDocument();
  expect(within(block).getByText("Off (mode Disabled)")).toBeInTheDocument();
  expect(within(block).queryByText("Ready")).not.toBeInTheDocument();
});

test("changing a mailbox to Disabled asks first and Cancel changes nothing", async () => {
  const fetchMock = mockApi({});
  const user = userEvent.setup({ delay: null });
  renderApp("/mailboxes");
  const block = await screen.findByRole("region", { name: MAILBOX.address });
  expect(within(block).getByText("Ready, dry run only")).toBeInTheDocument();
  await user.selectOptions(within(block).getByLabelText("Mode"), "disabled");
  const confirm = within(block).getByRole("group", { name: "Confirm Disabled" });
  expect(confirm).toHaveTextContent(`Change ${MAILBOX.address} to Disabled?`);
  await user.click(within(confirm).getByRole("button", { name: "Cancel" }));
  expect(within(block).getByLabelText("Mode")).toHaveValue("dry_run");
  expect(callsTo(fetchMock, "PATCH", "/api/mailboxes/7")).toHaveLength(0);

  await user.selectOptions(within(block).getByLabelText("Mode"), "disabled");
  await user.click(within(block).getByRole("button", { name: "Confirm disabled" }));
  await waitFor(() => expect(callsTo(fetchMock, "PATCH", "/api/mailboxes/7")).toHaveLength(1));
  expect(bodyOf(callsTo(fetchMock, "PATCH", "/api/mailboxes/7")[0])).toEqual({ send_mode: "disabled" });
});

// --- Campaigns ----------------------------------------------------------------------------------

test("a campaign shows today's first emails against its limit and its emails by state", async () => {
  mockApi({});
  renderApp("/campaigns");
  const block = await screen.findByRole("region", { name: "bookkeeping-q4" });
  expect(await within(block).findByText("4 of 25 first emails (this campaign)")).toBeInTheDocument();
  expect(within(block).getByText("9 of 25 (all campaigns)")).toBeInTheDocument();
  expect(
    within(block).getByText("12 contacts; 2 in review, 1 scheduled, 7 sent, 1 bounced, 3 discarded"),
  ).toBeInTheDocument();
  expect(within(block).getByRole("link", { name: "See its emails" })).toHaveAttribute("href", "/messages?campaign=3");
});

test("a campaign at its limit is flagged, and so is the cap of all campaigns", async () => {
  mockApi({
    "GET /api/campaigns/figures": () => ({
      status: 200,
      body: [{ ...CAMPAIGN_FIGURES, first_emails_today: 3, first_emails_today_all: 25 }],
    }),
  });
  renderApp("/campaigns");
  const block = await screen.findByRole("region", { name: "bookkeeping-q4" });
  expect(await within(block).findByText("3 of 25 first emails (this campaign)")).not.toHaveClass("badge-warn");
  expect(within(block).getByText("25 of 25 (all campaigns)")).toHaveClass("badge-warn");
});

test("a failed Undo keeps the reason on screen until closed", async () => {
  mockApi({
    ...queueAfterApproval(),
    "POST /api/messages/101/unapprove": () => ({
      status: 409,
      body: { detail: "Only an email you approved yourself can go back to review, and only before it is sent." },
    }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/review");
  await screen.findByRole("article", { name: /Brandco Accounting/ });
  await user.keyboard("a");
  const notice = await screen.findByRole("status", { name: "Approved" });
  await user.click(within(notice).getByRole("button", { name: "Undo" }));
  expect(await within(notice).findByRole("alert")).toHaveTextContent("only before it is sent");
  await user.click(within(notice).getByRole("button", { name: "Close" }));
  expect(screen.queryByRole("status", { name: "Approved" })).not.toBeInTheDocument();
});
