import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { CAMPAIGN, LESSONS, bodyOf, callsTo, mockApi } from "./fetchMock";
import { renderApp } from "./utils";

test("lessons are grouped by playbook and a note can be deactivated", async () => {
  const fetchMock = mockApi({
    "PATCH /api/lessons/1": () => ({ status: 200, body: { ...LESSONS[0], active: false } }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/lessons");

  expect(await screen.findByRole("heading", { name: "Lessons", level: 1 })).toBeInTheDocument();
  expect(
    screen.getByText("The 10 newest active notes of each playbook and type go into the drafter's prompt."),
  ).toBeInTheDocument();
  const bookkeeping = await screen.findByRole("table", { name: "Notes of outreach-bookkeeping" });
  const dental = screen.getByRole("table", { name: "Notes of outreach-dental" });
  expect(within(bookkeeping).getByText("Open with the missing hire, not with us.")).toBeInTheDocument();
  expect(within(bookkeeping).getByText("Answer the price question in one line.")).toBeInTheDocument();
  expect(within(dental).getByText("Skip the greeting about the weather.")).toBeInTheDocument();
  expect(within(bookkeeping).getByText("Cold email")).toBeInTheDocument();
  expect(within(bookkeeping).getByText("Redo")).toBeInTheDocument();
  expect(within(dental).getByText("Reject")).toBeInTheDocument();
  expect(within(bookkeeping).getByRole("button", { name: "Activate" })).toBeInTheDocument();

  await user.click(within(bookkeeping).getByRole("button", { name: "Deactivate" }));

  await waitFor(() => expect(callsTo(fetchMock, "PATCH", "/api/lessons/1")).toHaveLength(1));
  expect(bodyOf(callsTo(fetchMock, "PATCH", "/api/lessons/1")[0])).toEqual({ active: false });
  await waitFor(() => expect(callsTo(fetchMock, "GET", "/api/lessons").length).toBeGreaterThan(1));
});

/** Three campaigns over two playbooks, the later one listed first: the select sorts and dedupes. */
const CAMPAIGNS = [
  { ...CAMPAIGN, id: 3, playbook: "playbooks/outreach-dental.yaml" },
  { ...CAMPAIGN, id: 4, playbook: "playbooks/accounting_us.yaml" },
  { ...CAMPAIGN, id: 5, playbook: "playbooks/outreach-dental.yaml", status: "paused" },
];

test("the playbook select lists the playbooks of the campaigns, once each and sorted", async () => {
  mockApi({ "GET /api/campaigns": () => ({ status: 200, body: CAMPAIGNS }) });
  renderApp("/lessons");
  const select = await screen.findByLabelText("Playbook");
  await waitFor(() => expect(within(select).getAllByRole("option")).toHaveLength(2));
  expect(within(select).getAllByRole("option").map((option) => option.textContent)).toEqual([
    "playbooks/accounting_us.yaml",
    "playbooks/outreach-dental.yaml",
  ]);
  expect(select).toHaveValue("playbooks/accounting_us.yaml");
  expect(screen.queryByText("Create a campaign first.")).not.toBeInTheDocument();
});

test("with no campaigns the form asks for one first and cannot add", async () => {
  const fetchMock = mockApi({ "GET /api/campaigns": () => ({ status: 200, body: [] }) });
  const user = userEvent.setup({ delay: null });
  renderApp("/lessons");
  expect(await screen.findByText("Create a campaign first.")).toBeInTheDocument();
  await user.type(screen.getByLabelText("Note"), "Never promise a date.");
  expect(screen.getByRole("button", { name: "Add note" })).toBeDisabled();
  expect(screen.getByLabelText("Playbook")).toBeDisabled();
  expect(callsTo(fetchMock, "POST", "/api/lessons")).toHaveLength(0);
});

test("a manual note is added to its playbook", async () => {
  const fetchMock = mockApi({
    "GET /api/campaigns": () => ({ status: 200, body: CAMPAIGNS }),
    "POST /api/lessons": () => ({ status: 201, body: { ...LESSONS[0], id: 9, source: "manual" } }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/lessons");
  await screen.findByRole("table", { name: "Notes of outreach-dental" });
  await screen.findByRole("option", { name: "playbooks/outreach-dental.yaml" });

  await user.selectOptions(screen.getByLabelText("Playbook"), "playbooks/outreach-dental.yaml");
  await user.selectOptions(screen.getByLabelText("Type"), "reply");
  await user.type(screen.getByLabelText("Note"), "Never promise a date.");
  await user.click(screen.getByRole("button", { name: "Add note" }));

  expect(await screen.findByRole("status", { name: "Add result" })).toHaveTextContent("Note added.");
  expect(bodyOf(callsTo(fetchMock, "POST", "/api/lessons")[0])).toEqual({
    playbook: "playbooks/outreach-dental.yaml",
    kind: "reply",
    body: "Never promise a date.",
  });
  expect(screen.getByLabelText("Note")).toHaveValue("");
});

test("a refused note shows why", async () => {
  mockApi({
    "POST /api/lessons": () => ({ status: 422, body: { detail: "a lesson needs some text" } }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/lessons");
  await screen.findByRole("table", { name: "Notes of outreach-dental" });
  await screen.findByRole("option", { name: CAMPAIGN.playbook });
  await user.type(screen.getByLabelText("Note"), "   x");
  await user.click(screen.getByRole("button", { name: "Add note" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("a lesson needs some text");
});

test("deleting a note asks for confirmation", async () => {
  const fetchMock = mockApi({
    "DELETE /api/lessons/3": () => ({ status: 204, body: null }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/lessons");
  const dental = await screen.findByRole("table", { name: "Notes of outreach-dental" });

  await user.click(within(dental).getAllByRole("button", { name: "Delete" })[0]);
  const group = await screen.findByRole("group", { name: /Delete/ });
  expect(group).toHaveTextContent("Delete this note? The drafters stop seeing it.");
  expect(callsTo(fetchMock, "DELETE", "/api/lessons/3")).toHaveLength(0);

  await user.click(within(group).getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("group", { name: /Delete/ })).not.toBeInTheDocument();
  expect(callsTo(fetchMock, "DELETE", "/api/lessons/3")).toHaveLength(0);

  await user.click(within(dental).getAllByRole("button", { name: "Delete" })[0]);
  await user.click(within(await screen.findByRole("group", { name: /Delete/ })).getByRole("button", { name: "Delete note" }));
  await waitFor(() => expect(callsTo(fetchMock, "DELETE", "/api/lessons/3")).toHaveLength(1));
});

test("with no notes the page explains where they come from", async () => {
  mockApi({ "GET /api/lessons": () => ({ status: 200, body: [] }) });
  renderApp("/lessons");
  expect(
    await screen.findByText("No notes yet. Redo and reject notes from the owner appear here, and you can add one by hand."),
  ).toBeInTheDocument();
});
