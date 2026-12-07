import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { AUTONOMY, bodyOf, callsTo, mockApi } from "./fetchMock";
import { formatDateTime } from "../src/lib/format";
import { renderApp } from "./utils";

const [SEND, CLASSIFY] = AUTONOMY;
const blockOf = (name: string) => screen.findByRole("region", { name });

test("the autonomy screen shows the count to 50 and offers promotion only when proposed", async () => {
  mockApi({});
  renderApp("/autonomy");
  const send = await blockOf("Send email");
  expect(within(send).getByText("37 of 50 approved without correction")).toBeInTheDocument();
  expect(within(send).queryByRole("button", { name: "Promote to autonomous" })).not.toBeInTheDocument();
  expect(within(send).getByText("initial")).toBeInTheDocument();
  const classify = await blockOf("Classify reply");
  expect(within(classify).getByText("50 of 50 approved without correction")).toBeInTheDocument();
  expect(within(classify).getByText(/Proposed/)).toBeInTheDocument();
  expect(screen.getAllByRole("button", { name: "Promote to autonomous" })).toHaveLength(1);
});

test("promoting posts to the action and shows the new level", async () => {
  let promoted = false;
  const fetchMock = mockApi({
    "GET /api/autonomy": () => ({
      status: 200,
      body: [SEND, promoted ? { ...CLASSIFY, level: "autonomous", proposal: false, clean_approvals: 0 } : CLASSIFY],
    }),
    "POST /api/autonomy/classify_reply/promote": () => {
      promoted = true;
      return { status: 200, body: { ...CLASSIFY, level: "autonomous", proposal: false, clean_approvals: 0 } };
    },
  });
  const user = userEvent.setup();
  renderApp("/autonomy");
  const classify = await blockOf("Classify reply");
  await user.click(within(classify).getByRole("button", { name: "Promote to autonomous" }));
  expect(callsTo(fetchMock, "POST", "/api/autonomy/classify_reply/promote")).toHaveLength(0);
  expect(within(classify).getByText(/approve and schedule emails on its own within the limits/)).toBeInTheDocument();
  await user.click(within(classify).getByRole("button", { name: "Confirm promote" }));
  await waitFor(() =>
    expect(within(classify).queryByRole("button", { name: "Promote to autonomous" })).not.toBeInTheDocument(),
  );
  expect(callsTo(fetchMock, "POST", "/api/autonomy/classify_reply/promote")).toHaveLength(1);
  expect(within(classify).getByText("Autonomous")).toBeInTheDocument();
});

test("a refused promotion shows the server's reason inline", async () => {
  mockApi({
    "POST /api/autonomy/classify_reply/promote": () => ({
      status: 409,
      body: { detail: "Promotion refused: the level is frozen." },
    }),
  });
  const user = userEvent.setup();
  renderApp("/autonomy");
  const classify = await blockOf("Classify reply");
  await user.click(within(classify).getByRole("button", { name: "Promote to autonomous" }));
  await user.click(within(classify).getByRole("button", { name: "Confirm promote" }));
  expect(await within(classify).findByRole("alert")).toHaveTextContent("Promotion refused: the level is frozen.");
});

test("demote and freeze ask for confirmation", async () => {
  const fetchMock = mockApi({
    "POST /api/autonomy/send_email/demote": () => ({ status: 200, body: SEND }),
    "POST /api/autonomy/send_email/freeze": () => ({ status: 200, body: { ...SEND, frozen: true } }),
  });
  const user = userEvent.setup();
  renderApp("/autonomy");
  const send = await blockOf("Send email");

  await user.click(within(send).getByRole("button", { name: "Demote" }));
  expect(callsTo(fetchMock, "POST", "/api/autonomy/send_email/demote")).toHaveLength(0);
  await user.click(within(send).getByRole("button", { name: "Cancel" }));
  expect(within(send).queryByRole("button", { name: "Confirm demote" })).not.toBeInTheDocument();
  await user.click(within(send).getByRole("button", { name: "Demote" }));
  await user.click(within(send).getByRole("button", { name: "Confirm demote" }));
  await waitFor(() => expect(callsTo(fetchMock, "POST", "/api/autonomy/send_email/demote")).toHaveLength(1));

  await user.click(within(send).getByRole("button", { name: "Freeze" }));
  expect(callsTo(fetchMock, "POST", "/api/autonomy/send_email/freeze")).toHaveLength(0);
  await user.click(within(send).getByRole("button", { name: "Confirm freeze" }));
  await waitFor(() => expect(callsTo(fetchMock, "POST", "/api/autonomy/send_email/freeze")).toHaveLength(1));
  expect(bodyOf(callsTo(fetchMock, "POST", "/api/autonomy/send_email/freeze")[0])).toEqual({ frozen: true });
});

test("a frozen action offers Unfreeze and says it is frozen", async () => {
  const fetchMock = mockApi({
    "GET /api/autonomy": () => ({ status: 200, body: [{ ...SEND, frozen: true }, CLASSIFY] }),
    "POST /api/autonomy/send_email/freeze": () => ({ status: 200, body: SEND }),
  });
  const user = userEvent.setup();
  renderApp("/autonomy");
  const send = await blockOf("Send email");
  expect(within(send).getByText(/Frozen/)).toBeInTheDocument();
  await user.click(within(send).getByRole("button", { name: "Unfreeze" }));
  await user.click(within(send).getByRole("button", { name: "Confirm unfreeze" }));
  await waitFor(() => expect(callsTo(fetchMock, "POST", "/api/autonomy/send_email/freeze")).toHaveLength(1));
  expect(bodyOf(callsTo(fetchMock, "POST", "/api/autonomy/send_email/freeze")[0])).toEqual({ frozen: false });
});

test("the demotion text depends on the level", async () => {
  mockApi({
    "GET /api/autonomy": () => ({ status: 200, body: [SEND, { ...CLASSIFY, level: "autonomous", proposal: false }] }),
  });
  const user = userEvent.setup();
  renderApp("/autonomy");
  const send = await blockOf("Send email");
  await user.click(within(send).getByRole("button", { name: "Demote" }));
  expect(within(send).getByText(/The counter of approvals without correction restarts\./)).toBeInTheDocument();
  const classify = await blockOf("Classify reply");
  await user.click(within(classify).getByRole("button", { name: "Demote" }));
  expect(within(classify).getByText(/not yet sent go back to review; the counter restarts\./)).toBeInTheDocument();
});

test("autonomy lists reply_email with the causes that sent it back", async () => {
  mockApi({});
  renderApp("/autonomy");
  const reply = await blockOf("Reply to email");
  expect(within(reply).getByText("12 of 50 approved without correction")).toBeInTheDocument();
  expect(within(reply).getByText("owner_corrected_auto_reply").parentElement).toHaveTextContent(
    "The owner corrected an automatic reply",
  );
  expect(within(reply).getByText("mailbox_paused").parentElement).toHaveTextContent("A mailbox was paused");
  expect(within(reply).getByText("repair").parentElement).toHaveTextContent("Repaired by the system");
  expect(screen.getAllByRole("heading", { level: 2 }).map((heading) => heading.textContent)).toEqual([
    "Send email",
    "Classify reply",
    "Reply to email",
  ]);
});

test("a promotion refused because a mailbox is paused shows the server sentence", async () => {
  mockApi({
    "POST /api/autonomy/classify_reply/promote": () => ({
      status: 409,
      body: { detail: "A mailbox is paused; resume it before promoting." },
    }),
  });
  const user = userEvent.setup();
  renderApp("/autonomy");
  const classify = await blockOf("Classify reply");
  await user.click(within(classify).getByRole("button", { name: "Promote to autonomous" }));
  await user.click(within(classify).getByRole("button", { name: "Confirm promote" }));
  expect(await within(classify).findByRole("alert")).toHaveTextContent(
    "A mailbox is paused; resume it before promoting.",
  );
});

test("a postponed proposal says until when", async () => {
  mockApi({
    "GET /api/autonomy": () => ({
      status: 200,
      body: [
        { ...SEND, clean_approvals: 50, proposal: false, proposal_snoozed_at: "2026-11-03T18:00:00+00:00" },
        CLASSIFY,
      ],
    }),
  });
  renderApp("/autonomy");
  const send = await blockOf("Send email");
  expect(within(send).getByText(`Postponed until ${formatDateTime("2026-11-10T18:00:00+00:00")}`)).toBeInTheDocument();
  expect(within(send).queryByText("None yet")).not.toBeInTheDocument();
  const classify = await blockOf("Classify reply");
  expect(within(classify).getByText(/Proposed/)).toBeInTheDocument();
});

test("a discarded automatic reply has its own label", async () => {
  const reply = AUTONOMY[2];
  mockApi({
    "GET /api/autonomy": () => ({
      status: 200,
      body: [
        SEND,
        CLASSIFY,
        {
          ...reply,
          history: [
            { level: "with_approval", since: "2026-10-29T09:00:00+00:00", change_reason: "owner_discarded_auto_reply", changed_by: "owner" },
          ],
        },
      ],
    }),
  });
  renderApp("/autonomy");
  const block = await blockOf("Reply to email");
  expect(within(block).getByText("owner_discarded_auto_reply").parentElement).toHaveTextContent(
    "The owner discarded an automatic reply",
  );
});

test("a pending proposal can be postponed after a confirmation, and the server's answer replaces it", async () => {
  let postponed = false;
  const after = { ...CLASSIFY, proposed_at: null, proposal_snoozed_at: "2026-11-03T18:00:00+00:00" };
  const fetchMock = mockApi({
    "GET /api/autonomy": () => ({ status: 200, body: [SEND, postponed ? after : CLASSIFY] }),
    "POST /api/autonomy/classify_reply/postpone": () => {
      postponed = true;
      return { status: 200, body: after };
    },
  });
  const user = userEvent.setup();
  renderApp("/autonomy");
  const classify = await blockOf("Classify reply");
  expect(within(classify).getByRole("button", { name: "Promote to autonomous" })).toBeInTheDocument();
  await user.click(within(classify).getByRole("button", { name: "Postpone" }));
  expect(callsTo(fetchMock, "POST", "/api/autonomy/classify_reply/postpone")).toHaveLength(0);
  await user.click(within(classify).getByRole("button", { name: "Confirm postpone" }));
  await waitFor(() => expect(within(classify).queryByRole("button", { name: "Postpone" })).not.toBeInTheDocument());
  expect(callsTo(fetchMock, "POST", "/api/autonomy/classify_reply/postpone")).toHaveLength(1);
  expect(within(classify).getByText(/Postponed until/)).toBeInTheDocument();
  // The owner can still promote after postponing: the explicit promote overrides it.
  expect(within(classify).getByRole("button", { name: "Promote to autonomous" })).toBeInTheDocument();
});

test("there is nothing to postpone without a pending proposal", async () => {
  mockApi({});
  renderApp("/autonomy");
  const send = await blockOf("Send email");
  expect(within(send).queryByRole("button", { name: "Postpone" })).not.toBeInTheDocument();
});

test("a refused postponement shows the server's reason", async () => {
  mockApi({
    "POST /api/autonomy/classify_reply/postpone": () => ({ status: 409, body: { detail: "No proposal is pending." } }),
  });
  const user = userEvent.setup();
  renderApp("/autonomy");
  const classify = await blockOf("Classify reply");
  await user.click(within(classify).getByRole("button", { name: "Postpone" }));
  await user.click(within(classify).getByRole("button", { name: "Confirm postpone" }));
  expect(await within(classify).findByRole("alert")).toHaveTextContent("No proposal is pending.");
});
