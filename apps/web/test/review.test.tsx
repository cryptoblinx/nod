import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { REPLY_HARBOR, REVIEW_ITEM, REVIEW_ITEM_2, REVIEW_ITEM_REPLY, REVIEW_QUEUE, type Routes, bodyOf, callsTo, mockApi } from "./fetchMock";
import { renderApp } from "./utils";

const cardOf = (company: RegExp | string) => screen.findByRole("article", { name: company });

/** A review endpoint with memory: an approved, redone or discarded email leaves the queue. */
function statefulQueue(): Routes {
  const gone = new Set<number>();
  const leave = (item: { id: number }) => () => {
    gone.add(item.id);
    return { status: 200, body: { ...item, status: "scheduled" } };
  };
  return {
    "GET /api/review": () => ({
      status: 200,
      body: { ...REVIEW_QUEUE, items: REVIEW_QUEUE.items.filter((item) => !gone.has(item.id)) },
    }),
    "POST /api/messages/101/approve": leave(REVIEW_ITEM),
    "POST /api/messages/101/redo": leave(REVIEW_ITEM),
    "POST /api/messages/101/discard": leave(REVIEW_ITEM),
    "POST /api/messages/102/discard": leave(REVIEW_ITEM_2),
  };
}

test("the queue shows the hook, the contact source and the footer", async () => {
  mockApi({});
  renderApp("/review");
  const card = await cardOf(/Brandco Accounting/);
  const hook = within(card).getByRole("link", { name: "Senior Accountant" });
  expect(hook).toHaveAttribute("href", REVIEW_ITEM.signal_url);
  expect(hook).toHaveAttribute("target", "_blank");
  expect(hook).toHaveAttribute("rel", expect.stringContaining("noreferrer"));
  expect(within(card).getByText(/Ana Brandt/)).toBeInTheDocument();
  expect(within(card).getByText(/Controller/)).toBeInTheDocument();
  expect(within(card).getByText(/Company website/)).toBeInTheDocument();
  expect(within(card).getByLabelText("Subject")).toHaveValue(REVIEW_ITEM.subject);
  expect(within(card).getByLabelText("Body")).toHaveValue(REVIEW_ITEM.body);
  const footer = within(card).getByText(/Unsubscribe: https:\/\/nod\.example\.com\/u\/token-101/);
  expect(footer).toBeInTheDocument();
  expect(footer.closest("textarea, input")).toBeNull();
  const second = await cardOf(/Northwind Bookkeeping/);
  expect(within(second).getByText("The contact has no verified address.")).toBeInTheDocument();
  expect(within(second).getByText("Avoid the phrase 'just checking in'.")).toBeInTheDocument();
  expect(within(second).queryByText(/\$/)).not.toBeInTheDocument();
});

test("A approves with the hash that was shown and moves to the next card", async () => {
  const fetchMock = mockApi(statefulQueue());
  const user = userEvent.setup();
  renderApp("/review");
  await cardOf(/Brandco Accounting/);
  await user.keyboard("a");
  await waitFor(() => expect(callsTo(fetchMock, "POST", "/api/messages/101/approve")).toHaveLength(1));
  expect(bodyOf(callsTo(fetchMock, "POST", "/api/messages/101/approve")[0])).toEqual({
    hash: REVIEW_ITEM.content_hash,
  });
  const next = await cardOf(/Northwind Bookkeeping/);
  await waitFor(() => expect(next).toHaveFocus());
  await waitFor(() =>
    expect(screen.queryByRole("article", { name: /Brandco Accounting/ })).not.toBeInTheDocument(),
  );
});

test("a 409 on approve shows the reload message and keeps the card", async () => {
  const detail = "This email changed since you opened it. Reload it before approving.";
  mockApi({ "POST /api/messages/101/approve": () => ({ status: 409, body: { detail } }) });
  const user = userEvent.setup();
  renderApp("/review");
  const card = await cardOf(/Brandco Accounting/);
  await user.click(within(card).getByRole("button", { name: "Approve" }));
  expect(await within(card).findByRole("alert")).toHaveTextContent(detail);
  expect(card).toBeInTheDocument();
  expect(within(card).getByRole("button", { name: "Approve" })).toBeEnabled();
});

test("keys do nothing while typing in the body", async () => {
  const fetchMock = mockApi({});
  const user = userEvent.setup();
  renderApp("/review");
  const card = await cardOf(/Brandco Accounting/);
  const body = within(card).getByLabelText("Body");
  await user.click(body);
  await user.keyboard("a d r j");
  expect(body).toHaveValue(`${REVIEW_ITEM.body}a d r j`);
  expect(fetchMock.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(0);
  expect(screen.queryByRole("button", { name: "Confirm discard" })).not.toBeInTheDocument();
  expect(screen.queryByLabelText("Note for the rewrite")).not.toBeInTheDocument();
  await user.keyboard("{Escape}");
  expect(body).not.toHaveFocus();
});

test("E puts the cursor in the body", async () => {
  mockApi({});
  const user = userEvent.setup();
  renderApp("/review");
  const card = await cardOf(/Brandco Accounting/);
  await user.keyboard("e");
  expect(within(card).getByLabelText("Body")).toHaveFocus();
});

test("J and K move between cards", async () => {
  mockApi({});
  const user = userEvent.setup();
  renderApp("/review");
  const first = await cardOf(/Brandco Accounting/);
  const second = await cardOf(/Northwind Bookkeeping/);
  await user.keyboard("j");
  await waitFor(() => expect(second).toHaveFocus());
  await user.keyboard("k");
  await waitFor(() => expect(first).toHaveFocus());
});

test("saving an edit sends PUT and shows the card as corrected", async () => {
  const edited = { ...REVIEW_ITEM, subject: "A better subject", corrected: true, content_hash: "c".repeat(64) };
  let saved = false;
  const fetchMock = mockApi({
    "GET /api/review": () => ({
      status: 200,
      body: { ...REVIEW_QUEUE, items: [saved ? edited : REVIEW_ITEM, REVIEW_ITEM_2] },
    }),
    "PUT /api/messages/101": () => {
      saved = true;
      return { status: 200, body: edited };
    },
  });
  const user = userEvent.setup();
  renderApp("/review");
  const card = await cardOf(/Brandco Accounting/);
  expect(within(card).queryByText("Corrected")).not.toBeInTheDocument();
  expect(within(card).getByRole("button", { name: "Save" })).toBeDisabled();
  const subject = within(card).getByLabelText("Subject");
  await user.clear(subject);
  await user.type(subject, "A better subject");
  await user.click(within(card).getByRole("button", { name: "Save" }));
  expect(await within(card).findByText("Corrected")).toBeInTheDocument();
  expect(bodyOf(callsTo(fetchMock, "PUT", "/api/messages/101")[0])).toEqual({
    subject: "A better subject",
    body: REVIEW_ITEM.body,
  });
});

test("approving unsaved edits is refused instead of approving the old text", async () => {
  const fetchMock = mockApi({});
  const user = userEvent.setup();
  renderApp("/review");
  const card = await cardOf(/Brandco Accounting/);
  await user.type(within(card).getByLabelText("Subject"), "!");
  await user.keyboard("{Escape}a");
  expect(await within(card).findByRole("alert")).toHaveTextContent("Save your edit before approving.");
  expect(callsTo(fetchMock, "POST", "/api/messages/101/approve")).toHaveLength(0);
});

test("R asks for a note and D needs a confirmation", async () => {
  const fetchMock = mockApi(statefulQueue());
  const user = userEvent.setup();
  renderApp("/review");
  await cardOf(/Brandco Accounting/);

  await user.keyboard("r");
  const note = await screen.findByLabelText("Note for the rewrite");
  expect(note).toHaveFocus();
  expect(screen.getByText("Kept as a standing note for this playbook.")).toBeInTheDocument();
  await user.type(note, "Mention the salary range{Enter}");
  await waitFor(() => expect(callsTo(fetchMock, "POST", "/api/messages/101/redo")).toHaveLength(1));
  expect(bodyOf(callsTo(fetchMock, "POST", "/api/messages/101/redo")[0])).toEqual({
    note: "Mention the salary range",
  });
});

test("D asks first, Enter confirms and Esc backs out", async () => {
  const fetchMock = mockApi(statefulQueue());
  const user = userEvent.setup();
  renderApp("/review");
  await cardOf(/Brandco Accounting/);

  await user.keyboard("d");
  expect(await screen.findByRole("button", { name: "Confirm discard" })).toBeInTheDocument();
  expect(callsTo(fetchMock, "POST", "/api/messages/101/discard")).toHaveLength(0);
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("button", { name: "Confirm discard" })).not.toBeInTheDocument();

  await user.keyboard("d");
  await screen.findByRole("button", { name: "Confirm discard" });
  await user.keyboard("{Enter}");
  await waitFor(() => expect(callsTo(fetchMock, "POST", "/api/messages/101/discard")).toHaveLength(1));
});

test("a discard without a note posts no body; with a note it posts the trimmed note", async () => {
  const fetchMock = mockApi(statefulQueue());
  const user = userEvent.setup();
  renderApp("/review");
  const card = await cardOf(/Brandco Accounting/);
  await user.click(within(card).getByRole("button", { name: "Discard" }));
  await user.type(within(card).getByLabelText("Note (optional)"), "   ");
  await user.click(within(card).getByRole("button", { name: "Confirm discard" }));
  await waitFor(() => expect(callsTo(fetchMock, "POST", "/api/messages/101/discard")).toHaveLength(1));
  expect(bodyOf(callsTo(fetchMock, "POST", "/api/messages/101/discard")[0])).toBeUndefined();

  const second = await cardOf(/Northwind Bookkeeping/);
  await user.click(within(second).getByRole("button", { name: "Discard" }));
  const note = within(second).getByLabelText("Note (optional)");
  expect(note).toHaveValue("");
  expect(note).toHaveAttribute("maxlength", "1000");
  expect(within(second).getByText(/reject notes start inactive/)).toBeInTheDocument();
  await user.type(note, " Too long for a first email. ");
  await user.click(within(second).getByRole("button", { name: "Confirm discard" }));
  const path = `/api/messages/${REVIEW_ITEM_2.id}/discard`;
  await waitFor(() => expect(callsTo(fetchMock, "POST", path)).toHaveLength(1));
  expect(bodyOf(callsTo(fetchMock, "POST", path)[0])).toEqual({ note: "Too long for a first email." });
});

test("Enter on the confirm button discards with the note typed above it", async () => {
  const fetchMock = mockApi(statefulQueue());
  const user = userEvent.setup();
  renderApp("/review");
  const card = await cardOf(/Brandco Accounting/);
  await user.click(within(card).getByRole("button", { name: "Discard" }));
  await user.type(within(card).getByLabelText("Note (optional)"), "Already a client.");
  within(card).getByRole("button", { name: "Confirm discard" }).focus();
  await user.keyboard("{Enter}");
  await waitFor(() => expect(callsTo(fetchMock, "POST", "/api/messages/101/discard")).toHaveLength(1));
  expect(bodyOf(callsTo(fetchMock, "POST", "/api/messages/101/discard")[0])).toEqual({ note: "Already a client." });
});

test("the Discard button also asks before it discards", async () => {
  const fetchMock = mockApi(statefulQueue());
  const user = userEvent.setup();
  renderApp("/review");
  const card = await cardOf(/Brandco Accounting/);
  await user.click(within(card).getByRole("button", { name: "Discard" }));
  expect(callsTo(fetchMock, "POST", "/api/messages/101/discard")).toHaveLength(0);
  await user.click(within(card).getByRole("button", { name: "Confirm discard" }));
  await waitFor(() => expect(callsTo(fetchMock, "POST", "/api/messages/101/discard")).toHaveLength(1));
});

test("the counters read first emails n of 25 and follow-ups n", async () => {
  mockApi({});
  renderApp("/review");
  expect(await screen.findByText("First emails 4 of 25")).toBeInTheDocument();
  expect(screen.getByText("Follow-ups 2")).toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "Day summary" })).not.toBeInTheDocument();
});

test("autonomous mode shows the day summary and the sample", async () => {
  const sample = {
    ...REVIEW_ITEM,
    id: 103,
    company: "Lakeside Tax",
    signal_title: "Tax Preparer",
    status: "scheduled",
    approved_by: "auto",
    scheduled_for: "2026-11-02T14:30:00+00:00",
    sample: true,
  };
  mockApi({
    "GET /api/review": () => ({
      status: 200,
      body: {
        ...REVIEW_QUEUE,
        mode: "autonomous",
        items: [REVIEW_ITEM_2, sample],
        summary: { sent: 7, replies: 2, bounces: 1, sample_ids: [103] },
      },
    }),
  });
  renderApp("/review");
  const summary = await screen.findByRole("region", { name: "Day summary" });
  expect(within(summary).getByText("Sent").nextElementSibling).toHaveTextContent("7");
  expect(within(summary).getByText("Replies").nextElementSibling).toHaveTextContent("2");
  expect(within(summary).getByText("Bounces").nextElementSibling).toHaveTextContent("1");
  const sampleSection = screen.getByRole("region", { name: "Sample to check" });
  const sampleCard = within(sampleSection).getByRole("article", { name: /Lakeside Tax/ });
  expect(within(sampleCard).queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
  expect(within(sampleCard).getByRole("button", { name: "Discard" })).toBeInTheDocument();
  expect(screen.getByRole("article", { name: /Northwind Bookkeeping/ })).toBeInTheDocument();
});

test("the header links to the review queue and the autonomy screen", async () => {
  mockApi({});
  const user = userEvent.setup();
  renderApp("/");
  await user.click(await screen.findByRole("link", { name: "Review" }));
  expect(await screen.findByRole("heading", { name: "Review" })).toBeInTheDocument();
  await user.click(screen.getByRole("link", { name: "Autonomy" }));
  expect(await screen.findByRole("heading", { name: "Autonomy" })).toBeInTheDocument();
});

test("an empty queue says so", async () => {
  mockApi({ "GET /api/review": () => ({ status: 200, body: { ...REVIEW_QUEUE, items: [] } }) });
  renderApp("/review");
  expect(await screen.findByText("Nothing waiting for review.")).toBeInTheDocument();
});

test("a held key does not repeat: auto-repeat sends nothing and opens nothing", async () => {
  const fetchMock = mockApi({});
  const user = userEvent.setup();
  renderApp("/review");
  await cardOf(/Brandco Accounting/);
  for (const key of ["a", "d", "r", "e", "j", "k", "Enter"]) {
    fireEvent.keyDown(document.body, { key, repeat: true });
  }
  await new Promise((resolve) => setTimeout(resolve, 50));
  expect(fetchMock.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(0);
  expect(screen.queryByRole("button", { name: "Confirm discard" })).not.toBeInTheDocument();
  expect(screen.queryByLabelText("Note for the rewrite")).not.toBeInTheDocument();

  // With the confirmation open and focused, a held Enter must not discard.
  await user.keyboard("d");
  const confirm = await screen.findByRole("button", { name: "Confirm discard" });
  fireEvent.keyDown(confirm, { key: "Enter", repeat: true });
  fireEvent.keyDown(document.body, { key: "Enter", repeat: true });
  await new Promise((resolve) => setTimeout(resolve, 50));
  expect(callsTo(fetchMock, "POST", "/api/messages/101/discard")).toHaveLength(0);
  expect(screen.getByRole("button", { name: "Confirm discard" })).toBeInTheDocument();
});

test("Enter after clicking Discard confirms it exactly once", async () => {
  const fetchMock = mockApi(statefulQueue());
  const user = userEvent.setup();
  renderApp("/review");
  const card = await cardOf(/Brandco Accounting/);
  await user.click(within(card).getByRole("button", { name: "Discard" }));
  await waitFor(() => expect(within(card).getByRole("button", { name: "Confirm discard" })).toHaveFocus());
  await user.keyboard("{Enter}");
  await waitFor(() => expect(callsTo(fetchMock, "POST", "/api/messages/101/discard")).toHaveLength(1));
  await new Promise((resolve) => setTimeout(resolve, 50));
  expect(callsTo(fetchMock, "POST", "/api/messages/101/discard")).toHaveLength(1);
});

test("Enter on Keep closes the discard confirmation and keeps the email", async () => {
  const fetchMock = mockApi(statefulQueue());
  const user = userEvent.setup();
  renderApp("/review");
  const card = await cardOf(/Brandco Accounting/);
  await user.keyboard("d");
  const keep = await within(card).findByRole("button", { name: "Keep" });
  keep.focus();
  await user.keyboard("{Enter}");
  expect(within(card).queryByRole("button", { name: "Confirm discard" })).not.toBeInTheDocument();
  expect(callsTo(fetchMock, "POST", "/api/messages/101/discard")).toHaveLength(0);
  expect(card).toBeInTheDocument();
});

test("a reply draft shows the thread and the reply badge", async () => {
  mockApi({
    "GET /api/review": () => ({ status: 200, body: { ...REVIEW_QUEUE, items: [REVIEW_ITEM_REPLY, REVIEW_ITEM] } }),
  });
  renderApp("/review");
  const reply = await cardOf(/Harbor Tax Group/);
  expect(within(reply).getByText("Reply")).toBeInTheDocument();
  const thread = within(reply).getByRole("blockquote");
  expect(thread).toHaveTextContent("Can you send two names by Friday?");
  expect(within(reply).getByLabelText("Body")).toHaveValue("Hi Dara,\n\nHappy to send two names this week.");
  // The prospect's text comes before the draft, so it is read first.
  expect(thread.compareDocumentPosition(within(reply).getByLabelText("Subject"))).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  // An answer carries the assistant's signature block, not the cold footer (M14).
  expect(within(reply).getByText("Signature, added automatically (read-only)")).toBeInTheDocument();
  expect(within(reply).queryByText(/^Footer/)).not.toBeInTheDocument();

  const cold = await cardOf(/Brandco Accounting/);
  expect(within(cold).getByText("Footer, added automatically (read-only)")).toBeInTheDocument();
  expect(within(cold).queryByText("Reply")).not.toBeInTheDocument();
  expect(within(cold).queryByRole("blockquote")).not.toBeInTheDocument();
});

test("the review keys still act on a reply draft", async () => {
  const fetchMock = mockApi({
    "GET /api/review": () => ({ status: 200, body: { ...REVIEW_QUEUE, items: [REVIEW_ITEM_REPLY] } }),
    "POST /api/messages/103/approve": () => ({ status: 200, body: { ...REVIEW_ITEM_REPLY, status: "scheduled" } }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/review");
  await cardOf(/Harbor Tax Group/);
  await user.keyboard("a");
  await waitFor(() => expect(callsTo(fetchMock, "POST", "/api/messages/103/approve")).toHaveLength(1));
  expect(bodyOf(callsTo(fetchMock, "POST", "/api/messages/103/approve")[0])).toEqual({ hash: "c".repeat(64) });
});

test("attended marks the reply with a single click", async () => {
  let attended = false;
  const fetchMock = mockApi({
    "GET /api/replies?unattended=1": () => ({ status: 200, body: attended ? [] : [REPLY_HARBOR] }),
    "POST /api/replies/61/attended": () => {
      attended = true;
      return { status: 200, body: { ...REPLY_HARBOR, handled_at: "2026-11-02T16:00:00+00:00", handled_by: "manual" } };
    },
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/review");
  const list = await screen.findByRole("region", { name: "Replies waiting" });
  const row = within(list).getByRole("listitem", { name: /Harbor Tax Group/ });
  expect(within(row).getByText("Dara Quinn")).toBeInTheDocument();
  expect(within(row).getByText("interested")).toBeInTheDocument();
  expect(within(row).getByText("Thanks for writing. Can you call me on Thursday?")).toBeInTheDocument();

  await user.click(within(row).getByRole("button", { name: "Attended" }));
  await waitFor(() => expect(callsTo(fetchMock, "POST", "/api/replies/61/attended")).toHaveLength(1));
  expect(bodyOf(callsTo(fetchMock, "POST", "/api/replies/61/attended")[0])).toBeUndefined();
  await waitFor(() => expect(screen.queryByRole("region", { name: "Replies waiting" })).not.toBeInTheDocument());
});

test("with no replies waiting there is no replies section", async () => {
  mockApi({});
  renderApp("/review");
  await cardOf(/Brandco Accounting/);
  expect(screen.queryByRole("region", { name: "Replies waiting" })).not.toBeInTheDocument();
});
