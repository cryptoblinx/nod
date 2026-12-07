import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { MAILBOX, UNCERTAIN_REPLY, UNCERTAIN_SENT, bodyOf, callsTo, mockApi } from "./fetchMock";
import { LIVE_NOTE_TEXT as LIVE_NOTE } from "../src/pages/mailboxes/ModeControl";
import { renderApp } from "./utils";

const mailboxBlock = () => screen.findByRole("region", { name: MAILBOX.address });

test("a mailbox shows its reading and sending state, the day's count, the ramp and a pause reason", async () => {
  mockApi({
    "GET /api/mailboxes": () => ({
      status: 200,
      body: [
        {
          ...MAILBOX,
          status: { ...MAILBOX.status, send_status: "paused", pause_reason: "Bounce rate above the limit." },
        },
      ],
    }),
  });
  renderApp("/mailboxes");
  const block = await mailboxBlock();
  expect(within(block).getByText("4 of 12")).toBeInTheDocument();
  expect(within(block).getByText("Ramping up")).toBeInTheDocument();
  expect(within(block).getByText("Not connected")).toBeInTheDocument();
  expect(within(block).getByText("Paused")).toBeInTheDocument();
  expect(within(block).getByText("Bounce rate above the limit.")).toBeInTheDocument();
});

const LOCKED_409 =
  "Live sending stays locked until G1-G6 are done, or until NOD_TEST_RECIPIENTS names the test addresses.";
const NOT_PUBLIC_409 =
  "Live sending needs the unsubscribe address (NOD_UNSUBSCRIBE_BASE_URL) on the public host (NOD_PUBLIC_HOST).";

test("live can be chosen, asks first, and nothing is sent on Cancel", async () => {
  const fetchMock = mockApi({});
  const user = userEvent.setup({ delay: null });
  renderApp("/mailboxes");
  const block = await mailboxBlock();
  const mode = within(block).getByLabelText("Mode");
  expect(within(mode).getByRole("option", { name: "Live" })).toBeEnabled();
  expect(within(block).getByText(LIVE_NOTE)).toBeInTheDocument();

  await user.selectOptions(mode, "live");
  const confirm = within(block).getByRole("group", { name: "Confirm live sending" });
  expect(confirm).toHaveTextContent(`Send real mail from ${MAILBOX.address}?`);
  await user.click(within(confirm).getByRole("button", { name: "Cancel" }));
  expect(within(block).queryByRole("group", { name: "Confirm live sending" })).not.toBeInTheDocument();
  expect(callsTo(fetchMock, "PATCH", "/api/mailboxes/7")).toHaveLength(0);
});

test("confirming live sends send_mode live and shows each server refusal as it is", async () => {
  const refusals = [LOCKED_409, "No live sender is configured yet.", NOT_PUBLIC_409];
  let answer = 0;
  const fetchMock = mockApi({
    "PATCH /api/mailboxes/7": () =>
      answer < refusals.length
        ? { status: 409, body: { detail: refusals[answer++] } }
        : { status: 200, body: { ...MAILBOX, send_mode: "live", status: { ...MAILBOX.status, send_mode: "live" } } },
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/mailboxes");
  const block = await mailboxBlock();

  for (const refusal of refusals) {
    await user.selectOptions(within(block).getByLabelText("Mode"), "live");
    await user.click(within(block).getByRole("button", { name: "Confirm live" }));
    expect(await within(block).findByRole("alert")).toHaveTextContent(refusal);
    expect(within(block).getByLabelText("Mode")).toHaveValue("dry_run");
  }
  const bodies = callsTo(fetchMock, "PATCH", "/api/mailboxes/7").map(bodyOf);
  expect(bodies).toEqual(refusals.map(() => ({ send_mode: "live" })));

  await user.selectOptions(within(block).getByLabelText("Mode"), "live");
  await user.click(within(block).getByRole("button", { name: "Confirm live" }));
  await waitFor(() => expect(within(block).queryByRole("alert")).not.toBeInTheDocument());
});

test("the limit and spacing of an existing mailbox are edited through the PATCH", async () => {
  let saved = MAILBOX;
  const fetchMock = mockApi({
    "GET /api/mailboxes": () => ({ status: 200, body: [saved] }),
    "PATCH /api/mailboxes/7": () => {
      saved = { ...MAILBOX, daily_limit: 20, spacing_minutes: 10 };
      return { status: 200, body: saved };
    },
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/mailboxes");
  const block = await mailboxBlock();
  const save = within(block).getByRole("button", { name: "Save limits" });
  expect(save).toBeDisabled();
  const limit = within(block).getByLabelText("Daily limit of this mailbox");
  expect(limit).toHaveValue(30);
  expect(limit).toHaveAttribute("max", "30");

  await user.clear(limit);
  await user.type(limit, "20");
  await user.clear(within(block).getByLabelText("Spacing of this mailbox (minutes)"));
  await user.type(within(block).getByLabelText("Spacing of this mailbox (minutes)"), "10");
  await user.click(save);

  await waitFor(() => expect(callsTo(fetchMock, "PATCH", "/api/mailboxes/7")).toHaveLength(1));
  expect(bodyOf(callsTo(fetchMock, "PATCH", "/api/mailboxes/7")[0])).toEqual({ daily_limit: 20, spacing_minutes: 10 });
  expect(await within(block).findByText("20 a day, 10 min apart")).toBeInTheDocument();
  expect(within(block).getByRole("button", { name: "Save limits" })).toBeDisabled();
});

test("a refused limit shows the server sentence", async () => {
  mockApi({
    "PATCH /api/mailboxes/7": () => ({ status: 422, body: { detail: "The daily limit must be between 1 and 30." } }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/mailboxes");
  const block = await mailboxBlock();
  const limit = within(block).getByLabelText("Daily limit of this mailbox");
  await user.clear(limit);
  await user.type(limit, "45");
  await user.click(within(block).getByRole("button", { name: "Save limits" }));
  expect(await within(block).findByRole("alert")).toHaveTextContent("The daily limit must be between 1 and 30.");
});

test("changing the mode patches the mailbox and a refusal is shown as it is", async () => {
  let refuse = true;
  const fetchMock = mockApi({
    "PATCH /api/mailboxes/7": () =>
      refuse
        ? { status: 409, body: { detail: "No live sender is configured yet." } }
        : { status: 200, body: { ...MAILBOX, send_mode: "disabled", status: { ...MAILBOX.status, send_mode: "disabled" } } },
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/mailboxes");
  const block = await mailboxBlock();
  await user.selectOptions(within(block).getByLabelText("Mode"), "disabled");
  await user.click(within(block).getByRole("button", { name: "Confirm disabled" }));
  expect(await within(block).findByRole("alert")).toHaveTextContent("No live sender is configured yet.");
  expect(bodyOf(callsTo(fetchMock, "PATCH", "/api/mailboxes/7")[0])).toEqual({ send_mode: "disabled" });
  expect(within(block).getByLabelText("Mode")).toHaveValue("dry_run");

  refuse = false;
  await user.selectOptions(within(block).getByLabelText("Mode"), "disabled");
  await user.click(within(block).getByRole("button", { name: "Confirm disabled" }));
  await waitFor(() => expect(within(block).queryByRole("alert")).not.toBeInTheDocument());
});

test("a mailbox can be added in dry run with its limit and spacing", async () => {
  const fetchMock = mockApi({
    "POST /api/mailboxes": () => ({ status: 201, body: { ...MAILBOX, id: 8, address: "new@sender.example.com" } }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/mailboxes");
  await mailboxBlock();
  const modes = screen.getByLabelText("Mode for the new mailbox");
  expect(within(modes).queryByRole("option", { name: "Live" })).not.toBeInTheDocument();
  await user.type(screen.getByLabelText("Address"), "new@sender.example.com");
  await user.type(screen.getByLabelText("Display name"), "New Sender");
  await user.type(screen.getByLabelText("Provider"), "samplemail");
  await user.clear(screen.getByLabelText("Daily limit"));
  await user.type(screen.getByLabelText("Daily limit"), "30");
  await user.clear(screen.getByLabelText("Spacing (minutes)"));
  await user.type(screen.getByLabelText("Spacing (minutes)"), "0");
  await user.selectOptions(modes, "dry_run");
  await user.click(screen.getByRole("button", { name: "Add mailbox" }));

  await waitFor(() => expect(callsTo(fetchMock, "POST", "/api/mailboxes")).toHaveLength(1));
  expect(bodyOf(callsTo(fetchMock, "POST", "/api/mailboxes")[0])).toEqual({
    address: "new@sender.example.com",
    display_name: "New Sender",
    provider: "samplemail",
    daily_limit: 30,
    spacing_minutes: 0,
    send_mode: "dry_run",
  });
});

test("a refused new mailbox shows why", async () => {
  mockApi({
    "POST /api/mailboxes": () => ({ status: 409, body: { detail: "That mailbox already exists." } }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/mailboxes");
  await mailboxBlock();
  await user.type(screen.getByLabelText("Address"), "sales@sender.example.com");
  await user.type(screen.getByLabelText("Display name"), "Sample Sender");
  await user.type(screen.getByLabelText("Provider"), "samplemail");
  await user.click(screen.getByRole("button", { name: "Add mailbox" }));
  expect(await screen.findByText("That mailbox already exists.")).toBeInTheDocument();
});

const PAUSED = {
  ...MAILBOX,
  status: { ...MAILBOX.status, send_status: "paused", pause_reason: "send_errors" },
};

test("a paused mailbox is resumed only after a confirmation", async () => {
  let paused = true;
  const fetchMock = mockApi({
    "GET /api/mailboxes": () => ({ status: 200, body: [paused ? PAUSED : MAILBOX] }),
    "POST /api/mailboxes/7/resume": () => {
      paused = false;
      return { status: 200, body: MAILBOX };
    },
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/mailboxes");
  const block = await mailboxBlock();

  await user.click(within(block).getByRole("button", { name: "Resume sending" }));
  const confirm = within(block).getByRole("group", { name: "Confirm resume" });
  expect(confirm).toHaveTextContent("The send level stays where it is.");
  await user.click(within(confirm).getByRole("button", { name: "Cancel" }));
  expect(callsTo(fetchMock, "POST", "/api/mailboxes/7/resume")).toHaveLength(0);

  await user.click(within(block).getByRole("button", { name: "Resume sending" }));
  await user.click(within(block).getByRole("button", { name: "Confirm resume" }));
  await waitFor(() => expect(within(block).queryByRole("button", { name: "Resume sending" })).not.toBeInTheDocument());
  expect(callsTo(fetchMock, "POST", "/api/mailboxes/7/resume")).toHaveLength(1);
  expect(within(block).getByText("Ready, dry run only")).toBeInTheDocument();
});

test("a mailbox that is sending shows no resume button", async () => {
  mockApi({});
  renderApp("/mailboxes");
  const block = await mailboxBlock();
  expect(within(block).queryByRole("button", { name: "Resume sending" })).not.toBeInTheDocument();
});

test("a refused resume is shown as it is", async () => {
  mockApi({
    "GET /api/mailboxes": () => ({ status: 200, body: [PAUSED] }),
    "POST /api/mailboxes/7/resume": () => ({ status: 404, body: { detail: "Unknown mailbox." } }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/mailboxes");
  const block = await mailboxBlock();
  await user.click(within(block).getByRole("button", { name: "Resume sending" }));
  await user.click(within(block).getByRole("button", { name: "Confirm resume" }));
  expect(await within(block).findByRole("alert")).toHaveTextContent("Unknown mailbox.");
});

test("the daily limit field stops at 30", async () => {
  mockApi({});
  renderApp("/mailboxes");
  await mailboxBlock();
  expect(screen.getByLabelText("Daily limit")).toHaveAttribute("max", "30");
});

test("a mailbox shows its provider and when it was last read, or that it never was", async () => {
  mockApi({
    "GET /api/mailboxes": () => ({
      status: 200,
      body: [
        MAILBOX,
        { ...MAILBOX, id: 8, address: "ops@sender.example.com", last_read_at: "2026-11-02T10:30:00+00:00", reads_sent_folder: true },
      ],
    }),
    "GET /api/mailboxes/8/uncertain": () => ({ status: 200, body: [] }),
  });
  renderApp("/mailboxes");
  const first = await mailboxBlock();
  expect(within(first).getByText("samplemail, America/Chicago")).toBeInTheDocument();
  expect(within(first).getByText("never")).toBeInTheDocument();
  expect(within(first).getByText("Not read")).toBeInTheDocument();
  const second = await screen.findByRole("region", { name: "ops@sender.example.com" });
  expect(within(second).queryByText("never")).not.toBeInTheDocument();
  expect(within(second).getByText("Read")).toBeInTheDocument();
});

test("uncertain rows need a confirmation and send the right body", async () => {
  let left = [UNCERTAIN_SENT, UNCERTAIN_REPLY];
  const fetchMock = mockApi({
    "GET /api/mailboxes/7/uncertain": () => ({ status: 200, body: left }),
    "POST /api/messages/31/confirm-sent": () => {
      left = left.filter((row) => row.id !== 31);
      return { status: 200, body: { id: 31, status: "sent", kind: "cold", sent_at: "2026-11-02T15:00:00+00:00" } };
    },
    "POST /api/messages/32/not-sent": () => {
      left = left.filter((row) => row.id !== 32);
      return { status: 200, body: { id: 32, status: "in_review", kind: "reply", sent_at: null } };
    },
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/mailboxes");
  const block = await mailboxBlock();
  const section = await within(block).findByRole("region", { name: "Uncertain sends" });
  const rowOf = (name: string) => within(section).getByRole("listitem", { name });
  expect(within(rowOf("Your Senior Accountant opening")).getByText(/Brandco Accounting/)).toBeInTheDocument();
  expect(within(rowOf("Re: Your Staff Accountant opening")).getByText("Reply")).toBeInTheDocument();

  // Nothing is sent by the first click; Cancel backs out.
  const first = rowOf("Your Senior Accountant opening");
  await user.click(within(first).getByRole("button", { name: "Confirm sent" }));
  const sentGroup = within(first).getByRole("group", { name: "Confirm marking as sent" });
  expect(sentGroup).toHaveTextContent("marks it sent and advances the lead");
  expect(within(sentGroup).getByRole("button", { name: "Yes, it was sent" })).toHaveFocus();
  expect(callsTo(fetchMock, "POST", "/api/messages/31/confirm-sent")).toHaveLength(0);
  await user.click(within(sentGroup).getByRole("button", { name: "Cancel" }));
  expect(within(first).getByRole("button", { name: "Confirm sent" })).toBeInTheDocument();
  expect(callsTo(fetchMock, "POST", "/api/messages/31/confirm-sent")).toHaveLength(0);

  await user.click(within(first).getByRole("button", { name: "Confirm sent" }));
  await user.click(within(first).getByRole("button", { name: "Yes, it was sent" }));
  await waitFor(() => expect(callsTo(fetchMock, "POST", "/api/messages/31/confirm-sent")).toHaveLength(1));
  expect(bodyOf(callsTo(fetchMock, "POST", "/api/messages/31/confirm-sent")[0])).toBeUndefined();
  await waitFor(() =>
    expect(within(section).queryByRole("listitem", { name: "Your Senior Accountant opening" })).not.toBeInTheDocument(),
  );
  expect(callsTo(fetchMock, "POST", "/api/messages/32/not-sent")).toHaveLength(0);

  // The other answer goes to its own endpoint and says where the mail goes.
  const second = rowOf("Re: Your Staff Accountant opening");
  await user.click(within(second).getByRole("button", { name: "Not sent" }));
  const notSentGroup = within(second).getByRole("group", { name: "Confirm marking as not sent" });
  expect(notSentGroup).toHaveTextContent("returns it to the review queue");
  await user.click(within(notSentGroup).getByRole("button", { name: "Yes, it was not sent" }));
  await waitFor(() => expect(callsTo(fetchMock, "POST", "/api/messages/32/not-sent")).toHaveLength(1));
  await waitFor(() => expect(within(block).queryByRole("region", { name: "Uncertain sends" })).not.toBeInTheDocument());
  expect(callsTo(fetchMock, "GET", "/api/mailboxes/7/uncertain").length).toBeGreaterThan(2);
});

test("a refused settle shows the server sentence and keeps the row", async () => {
  mockApi({
    "GET /api/mailboxes/7/uncertain": () => ({ status: 200, body: [UNCERTAIN_SENT] }),
    "POST /api/messages/31/confirm-sent": () => ({
      status: 409,
      body: { detail: "This email is not waiting for a decision." },
    }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/mailboxes");
  const block = await mailboxBlock();
  await user.click(await within(block).findByRole("button", { name: "Confirm sent" }));
  await user.click(within(block).getByRole("button", { name: "Yes, it was sent" }));
  expect(await within(block).findByRole("alert")).toHaveTextContent("This email is not waiting for a decision.");
});
