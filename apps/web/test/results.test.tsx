import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { bodyOf, callsTo, mockApi } from "./fetchMock";
import { renderApp } from "./utils";

test("results show rates by segment, variant and step", async () => {
  mockApi({});
  renderApp("/results");
  const table = await screen.findByRole("table", { name: "Results by segment, variant and step" });
  const [first, second] = within(table).getAllByRole("row").slice(1);
  const cells = (row: HTMLElement) => within(row).getAllByRole("cell").map((cell) => cell.textContent);
  expect(cells(first)).toEqual(["bookkeeping", "A", "1", "40", "38", "95.0%", "5", "12.5%", "2", "5.0%"]);
  expect(cells(second)).toEqual(["No segment", "B", "2", "30", "27", "90.0%", "1", "3.3%", "0", "0.0%"]);
  expect(screen.getByText("$12.50")).toBeInTheDocument();
  expect(screen.getByText("$0.25")).toBeInTheDocument();
});

test("a total with an unknown cost is marked partial", async () => {
  mockApi({
    "GET /api/results": () => ({
      status: 200,
      body: { rows: [], cost_usd_total: 1.5, cost_per_lead: 0.5, cost_complete: false },
    }),
  });
  renderApp("/results");
  expect(await screen.findByText("partial")).toBeInTheDocument();
});

test("a complete total is not marked partial", async () => {
  mockApi({});
  renderApp("/results");
  await screen.findByText("$12.50");
  expect(screen.queryByText("partial")).not.toBeInTheDocument();
});

test("an empty results table says so", async () => {
  mockApi({
    "GET /api/results": () => ({ status: 200, body: { rows: [], cost_usd_total: 0, cost_per_lead: 0, cost_complete: true } }),
  });
  renderApp("/results");
  expect(await screen.findByText("No messages have been sent yet.")).toBeInTheDocument();
});

test("an outcome is recorded on a sent message", async () => {
  const fetchMock = mockApi({
    "POST /api/messages/41/outcomes": () => ({
      status: 201,
      body: { id: 1, message_id: 41, kind: "meeting", occurred_on: "2026-11-03", notes: null, amount: null, actor: "user:admin" },
    }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/results");
  await screen.findByRole("table");
  await user.type(screen.getByLabelText("Message id"), "41");
  await user.selectOptions(screen.getByLabelText("Outcome"), "meeting");
  await user.clear(screen.getByLabelText("Date"));
  await user.type(screen.getByLabelText("Date"), "2026-11-03");
  await user.type(screen.getByLabelText("Notes"), "Call booked");
  await user.type(screen.getByLabelText("Amount (USD)"), "1500.50");
  await user.click(screen.getByRole("button", { name: "Record outcome" }));

  expect(await screen.findByText("Outcome recorded.")).toBeInTheDocument();
  expect(bodyOf(callsTo(fetchMock, "POST", "/api/messages/41/outcomes")[0])).toEqual({
    kind: "meeting",
    occurred_on: "2026-11-03",
    notes: "Call booked",
    amount: 1500.5,
  });
  await waitFor(() => expect(callsTo(fetchMock, "GET", "/api/results").length).toBeGreaterThan(1));
});

test("an outcome on a message that was not sent shows the server's reason", async () => {
  mockApi({
    "POST /api/messages/42/outcomes": () => ({
      status: 409,
      body: { detail: "Only a sent message can have an outcome." },
    }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/results");
  await screen.findByRole("table");
  await user.type(screen.getByLabelText("Message id"), "42");
  await user.click(screen.getByRole("button", { name: "Record outcome" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Only a sent message can have an outcome.");
});
