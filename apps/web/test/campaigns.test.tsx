import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { CAMPAIGN, MAILBOX, bodyOf, callsTo, mockApi } from "./fetchMock";
import { renderApp } from "./utils";

test("creates a campaign from its name and mailbox", async () => {
  const fetchMock = mockApi({
    "POST /api/campaigns": () => ({ status: 201, body: { ...CAMPAIGN, id: 4, name: "consulting-us-e2e" } }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/campaigns");

  await screen.findByLabelText("Name");
  await user.type(screen.getByLabelText("Name"), "  consulting-us-e2e ");
  await user.selectOptions(screen.getByLabelText("Mailbox"), "7");
  fireEvent.change(screen.getByLabelText("Window start"), { target: { value: "00:00" } });
  fireEvent.change(screen.getByLabelText("Window end"), { target: { value: "23:59" } });
  for (const day of ["Sat", "Sun"]) await user.click(screen.getByRole("checkbox", { name: day }));
  await user.clear(screen.getByLabelText("Daily limit"));
  await user.type(screen.getByLabelText("Daily limit"), "40");
  await user.type(screen.getByLabelText("Target role"), "Owner");
  await user.type(screen.getByLabelText("Signature"), "Sam");
  await user.type(screen.getByLabelText("What you offer"), " We set up booking software for restaurants. ");
  await user.type(screen.getByLabelText("Proof you may use (optional)"), "Ten years running restaurants.");
  await user.selectOptions(screen.getByLabelText("Language"), "es");
  await user.click(screen.getByRole("button", { name: "Create campaign" }));

  await waitFor(() => expect(callsTo(fetchMock, "POST", "/api/campaigns")).toHaveLength(1));
  expect(bodyOf(callsTo(fetchMock, "POST", "/api/campaigns")[0])).toEqual({
    name: "consulting-us-e2e",
    mailbox_id: MAILBOX.id,
    window_start: "00:00",
    window_end: "23:59",
    weekdays: [1, 2, 3, 4, 5, 6, 7],
    daily_limit: 40,
    target_title: "Owner",
    signature: "Sam",
    offer: "We set up booking software for restaurants.",
    proof: "Ten years running restaurants.",
    language: "es",
  });
});

test("a campaign needs a name before it can be created", async () => {
  mockApi({});
  renderApp("/campaigns");
  expect(await screen.findByRole("button", { name: "Create campaign" })).toBeDisabled();
});

test("a refused campaign shows the server's reason", async () => {
  mockApi({
    "POST /api/campaigns": () => ({ status: 422, body: { detail: "The mailbox is not usable." } }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/campaigns");
  await user.type(await screen.findByLabelText("Name"), "bookkeeping-q5");
  await user.click(screen.getByRole("button", { name: "Create campaign" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The mailbox is not usable.");
});

test("a campaign can be paused and resumed", async () => {
  let status = "active";
  const fetchMock = mockApi({
    "GET /api/campaigns": () => ({ status: 200, body: [{ ...CAMPAIGN, status }] }),
    "POST /api/campaigns/3/pause": () => {
      status = "paused";
      return { status: 200, body: { ...CAMPAIGN, status } };
    },
    "POST /api/campaigns/3/resume": () => {
      status = "active";
      return { status: 200, body: { ...CAMPAIGN, status } };
    },
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/campaigns");
  const block = await screen.findByRole("region", { name: "bookkeeping-q4" });
  expect(within(block).getByText("Active")).toBeInTheDocument();
  await user.click(within(block).getByRole("button", { name: "Pause" }));
  expect(await within(block).findByText("Paused")).toBeInTheDocument();
  expect(callsTo(fetchMock, "POST", "/api/campaigns/3/pause")).toHaveLength(1);
  await user.click(within(block).getByRole("button", { name: "Resume" }));
  expect(await within(block).findByText("Active")).toBeInTheDocument();
  expect(callsTo(fetchMock, "POST", "/api/campaigns/3/resume")).toHaveLength(1);
});

test("the steps editor saves the sequence and shows a refusal as it is", async () => {
  let refuse = true;
  const fetchMock = mockApi({
    "GET /api/campaigns/3/sequence": () => ({ status: 200, body: { steps: [] } }),
    "PUT /api/campaigns/3/sequence": (init) =>
      refuse
        ? { status: 409, body: { detail: "A step that already has messages cannot change." } }
        : { status: 200, body: JSON.parse(String(init.body)) },
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/campaigns");
  const block = await screen.findByRole("region", { name: "bookkeeping-q4" });
  await user.click(within(block).getByRole("button", { name: "Edit sequence" }));
  await user.click(await within(block).findByRole("button", { name: "Add step" }));
  await user.type(within(block).getByLabelText("Instructions"), "Mention the open role.");
  await user.click(within(block).getByRole("button", { name: "Save sequence" }));

  expect(await within(block).findByRole("alert")).toHaveTextContent("A step that already has messages cannot change.");
  expect(bodyOf(callsTo(fetchMock, "PUT", "/api/campaigns/3/sequence")[0])).toEqual({
    steps: [{ step: 1, variant: "A", wait_days: 0, instructions: "Mention the open role." }],
  });

  refuse = false;
  await user.click(within(block).getByRole("button", { name: "Add step" }));
  const rows = within(block).getAllByRole("group", { name: /^Step row/ });
  expect(rows).toHaveLength(2);
  await user.selectOptions(within(rows[1]).getByLabelText("Step"), "2");
  await user.selectOptions(within(rows[1]).getByLabelText("Variant"), "B");
  await user.clear(within(rows[1]).getByLabelText("Wait days"));
  await user.type(within(rows[1]).getByLabelText("Wait days"), "3");
  await user.type(within(rows[1]).getByLabelText("Instructions"), "Short follow-up.");
  await user.click(within(block).getByRole("button", { name: "Save sequence" }));
  expect(await within(block).findByText("Sequence saved.")).toBeInTheDocument();
  expect(bodyOf(callsTo(fetchMock, "PUT", "/api/campaigns/3/sequence")[1])).toEqual({
    steps: [
      { step: 1, variant: "A", wait_days: 0, instructions: "Mention the open role." },
      { step: 2, variant: "B", wait_days: 3, instructions: "Short follow-up." },
    ],
  });
});

test("a created campaign's schedule and limit can be changed", async () => {
  const fetchMock = mockApi({
    "PATCH /api/campaigns/3": (init) => ({ status: 200, body: { ...CAMPAIGN, ...JSON.parse(String(init.body)) } }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/campaigns");
  const block = await screen.findByRole("region", { name: "bookkeeping-q4" });
  await user.click(within(block).getByRole("button", { name: "Edit campaign" }));
  const form = within(block).getByRole("form", { name: "Edit bookkeeping-q4" });
  await user.clear(within(form).getByLabelText("Daily limit"));
  await user.type(within(form).getByLabelText("Daily limit"), "4");
  await user.click(within(form).getByRole("checkbox", { name: "Sat" }));
  expect(within(form).getByLabelText("What you offer")).toHaveValue("We set up booking software for restaurants.");
  await user.type(within(form).getByLabelText("Proof you may use (optional)"), "Ten years running restaurants.");
  await user.click(within(form).getByRole("button", { name: "Save campaign" }));

  await waitFor(() => expect(callsTo(fetchMock, "PATCH", "/api/campaigns/3")).toHaveLength(1));
  expect(bodyOf(callsTo(fetchMock, "PATCH", "/api/campaigns/3")[0])).toEqual({
    window_start: "08:00",
    window_end: "17:00",
    weekdays: [1, 2, 3, 4, 5, 6],
    default_timezone: "America/Chicago",
    daily_limit: 4,
    proof: "Ten years running restaurants.",
  });
});

test("a campaign is deleted only after a second click, and a refusal shows why", async () => {
  const fetchMock = mockApi({
    "DELETE /api/campaigns/3": () => ({
      status: 409,
      body: { detail: "This campaign already has contacts or emails: pause it instead." },
    }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/campaigns");
  const block = await screen.findByRole("region", { name: "bookkeeping-q4" });
  await user.click(within(block).getByRole("button", { name: "Delete campaign" }));
  expect(callsTo(fetchMock, "DELETE", "/api/campaigns/3")).toHaveLength(0);
  await user.click(within(block).getByRole("button", { name: "Yes, delete it" }));

  expect(await within(block).findByRole("alert")).toHaveTextContent("pause it instead");
  expect(callsTo(fetchMock, "DELETE", "/api/campaigns/3")).toHaveLength(1);
});

test("a new campaign starts with the 07:00 to 19:00 window", async () => {
  mockApi({});
  renderApp("/campaigns");

  expect(await screen.findByLabelText("Window start")).toHaveValue("07:00");
  expect(screen.getByLabelText("Window end")).toHaveValue("19:00");
});
