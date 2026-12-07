import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { CAMPAIGN, bodyOf, callsTo, mockApi } from "./fetchMock";
import { renderApp } from "./utils";

// A campaign set up end to end without ssh.

const TEST_LEAD = { lead_id: "x", company: "Prueba Uno LLC", campaign_id: 3, queued: true };

test("a test lead is added to the chosen campaign and says what comes next", async () => {
  const fetchMock = mockApi({ "POST /api/test-leads": () => ({ status: 201, body: TEST_LEAD }) });
  const user = userEvent.setup({ delay: null });
  renderApp("/campaigns");
  const form = await screen.findByRole("form", { name: "Add test lead" });
  await user.selectOptions(within(form).getByLabelText("Campaign of the test lead"), "bookkeeping-q4");
  await user.type(within(form).getByLabelText("Company name (optional)"), "Prueba Uno LLC");
  await user.click(within(form).getByRole("button", { name: "Add test lead" }));

  await waitFor(() => expect(callsTo(fetchMock, "POST", "/api/test-leads")).toHaveLength(1));
  expect(bodyOf(callsTo(fetchMock, "POST", "/api/test-leads")[0])).toEqual({
    campaign_id: 3,
    company: "Prueba Uno LLC",
  });
  expect(await within(form).findByRole("status")).toHaveTextContent(
    "Test lead added: Prueba Uno LLC. nod takes it on its next pass.",
  );
});

test("a test lead in a paused campaign says it waits", async () => {
  mockApi({
    "GET /api/campaigns": () => ({ status: 200, body: [{ ...CAMPAIGN, status: "paused" }] }),
    "POST /api/test-leads": () => ({ status: 201, body: { ...TEST_LEAD, queued: false } }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/campaigns");
  const form = await screen.findByRole("form", { name: "Add test lead" });
  await user.click(within(form).getByRole("button", { name: "Add test lead" }));
  expect(await within(form).findByRole("status")).toHaveTextContent("It waits until the campaign is active.");
});

test("a refused test lead shows why, for example when NOD_TEST_RECIPIENTS is not set", async () => {
  const fetchMock = mockApi({
    "POST /api/test-leads": () => ({
      status: 409,
      body: { detail: "Test leads need NOD_TEST_RECIPIENTS: the addresses a test email may go to." },
    }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/campaigns");
  const form = await screen.findByRole("form", { name: "Add test lead" });
  await user.click(within(form).getByRole("button", { name: "Add test lead" }));
  expect(await within(form).findByRole("alert")).toHaveTextContent("Test leads need NOD_TEST_RECIPIENTS");
  expect(bodyOf(callsTo(fetchMock, "POST", "/api/test-leads")[0])).toEqual({ campaign_id: 3 });
});

test("the campaigns page asks the API for campaigns and their figures only", async () => {
  const fetchMock = mockApi({});
  renderApp("/campaigns");
  await screen.findByRole("form", { name: "Add test lead" });
  const campaignGets = fetchMock.mock.calls
    .filter((call) => String((call[1] as RequestInit | undefined)?.method ?? "GET").toUpperCase() === "GET")
    .map((call) => String(call[0]))
    .filter((url) => url.startsWith("/api/campaign"));
  expect(new Set(campaignGets)).toEqual(new Set(["/api/campaigns", "/api/campaigns/figures"]));
});

test("each mailbox lists what live needs, marked one by one", async () => {
  mockApi({});
  renderApp("/mailboxes");
  const checklist = await screen.findByRole("region", { name: "What live needs" });
  const items = await within(checklist).findAllByRole("listitem");
  expect(items).toHaveLength(3);
  expect(within(items[0]).getByLabelText("Ready")).toBeInTheDocument();
  expect(within(items[1]).getByLabelText("Test addresses only")).toBeInTheDocument();
  expect(within(items[2]).getByLabelText("Missing")).toBeInTheDocument();
  expect(checklist).toHaveTextContent("1 missing: fix it before switching to live.");
});

test("each gate item says what must be true and how to check it", async () => {
  mockApi({});
  renderApp("/settings");
  const gate = await screen.findByRole("region", { name: "Live-sending gate" });
  expect(await within(gate).findByText(/The footer saved in Settings and seen in the test email/)).toBeInTheDocument();
  expect(gate).not.toHaveTextContent("Stage 5");
});
