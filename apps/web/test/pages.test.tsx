import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { AUDIT_PAGE, GATE, type Routes, mockApi } from "./fetchMock";
import { renderApp } from "./utils";

const G4 = GATE.items[3];
const NOTE_REQUIRED = "Add a note saying how this was confirmed.";

const auditPage = (offset: number, total = 120) => ({
  items: [
    { id: 1000 - offset, at: "2026-10-09T12:00:00+00:00", actor: "cli", action: `probe.${offset}`, entity: null, entity_id: null, details: { n: offset } },
  ],
  total,
  limit: 50,
  offset,
});

/** A gate endpoint with memory, like the server: a PUT to G4 changes what GET returns. */
function statefulGate(initialNote: string | null = null): Routes {
  const server = { note: initialNote };
  return {
    "GET /api/gate": () => ({
      status: 200,
      body: {
        ...GATE,
        items: GATE.items.map((item) =>
          item.code === "G4" && server.note !== null
            ? { ...item, done: true, done_at: "2026-10-09T12:00:00+00:00", note: server.note }
            : item,
        ),
      },
    }),
    "PUT /api/gate/G4": (init) => {
      const body = JSON.parse(String(init.body)) as { done: boolean; note: string | null };
      server.note = body.done ? body.note : null;
      return { status: 200, body: { ...G4, done: body.done } };
    },
  };
}

async function findRowOf(label: string): Promise<HTMLElement> {
  return (await screen.findByText(label)).closest("li") as HTMLElement;
}

test("the header links to the audit log and settings", async () => {
  mockApi({});
  const user = userEvent.setup();
  renderApp("/");
  await user.click(await screen.findByRole("link", { name: "Audit log" }));
  expect(await screen.findByRole("heading", { name: "Audit log" })).toBeInTheDocument();
  await user.click(screen.getByRole("link", { name: "Settings" }));
  expect(await screen.findByRole("heading", { name: "Settings" })).toBeInTheDocument();
});

test("the audit log lists events and pages through them", async () => {
  mockApi({
    "GET /api/audit?limit=50&offset=0": () => ({ status: 200, body: auditPage(0) }),
    "GET /api/audit?limit=50&offset=50": () => ({ status: 200, body: auditPage(50) }),
  });
  const user = userEvent.setup();
  renderApp("/audit");
  expect(await screen.findByRole("cell", { name: "probe.0" })).toBeInTheDocument();
  expect(screen.getByText("1–50 of 120")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "Next" }));
  expect(await screen.findByRole("cell", { name: "probe.50" })).toBeInTheDocument();
  expect(screen.getByText("51–100 of 120")).toBeInTheDocument();
});

test("the pager holds still while the next page loads", async () => {
  let release = () => {};
  const loaded = new Promise<void>((resolve) => {
    release = resolve;
  });
  mockApi({
    "GET /api/audit?limit=50&offset=0": () => ({ status: 200, body: auditPage(0) }),
    "GET /api/audit?limit=50&offset=50": async () => {
      await loaded;
      return { status: 200, body: auditPage(50) };
    },
  });
  const user = userEvent.setup();
  renderApp("/audit");
  await user.click(await screen.findByRole("button", { name: "Next" }));
  expect(screen.getByRole("cell", { name: "probe.0" })).toBeInTheDocument();
  expect(screen.getByText("1–50 of 120")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();
  release();
  expect(await screen.findByText("51–100 of 120")).toBeInTheDocument();
  expect(screen.getByRole("cell", { name: "probe.50" })).toBeInTheDocument();
  await waitFor(() => expect(screen.getByRole("button", { name: "Previous" })).toBeEnabled());
});

test("the last audit page ends at the total and has no next page", async () => {
  mockApi({
    "GET /api/audit?limit=50&offset=0": () => ({ status: 200, body: auditPage(0) }),
    "GET /api/audit?limit=50&offset=50": () => ({ status: 200, body: auditPage(50) }),
    "GET /api/audit?limit=50&offset=100": () => ({ status: 200, body: auditPage(100) }),
  });
  const user = userEvent.setup();
  renderApp("/audit");
  await user.click(await screen.findByRole("button", { name: "Next" }));
  await screen.findByRole("cell", { name: "probe.50" });
  await user.click(screen.getByRole("button", { name: "Next" }));
  expect(await screen.findByRole("cell", { name: "probe.100" })).toBeInTheDocument();
  expect(screen.getByText("101–120 of 120")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Previous" })).toBeEnabled();
});

test("an audit log with no events says so", async () => {
  mockApi({
    "GET /api/audit?limit=50&offset=0": () => ({ status: 200, body: { ...AUDIT_PAGE, items: [], total: 0 } }),
  });
  renderApp("/audit");
  expect(await screen.findByText("No events.")).toBeInTheDocument();
  expect(screen.getByText("0 events")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Previous" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();
});

test("the audit filter sends the action", async () => {
  const filtered = "/api/audit?limit=50&offset=0&action=auth.login";
  const fetchMock = mockApi({
    [`GET ${filtered}`]: () => ({ status: 200, body: { ...AUDIT_PAGE, items: [AUDIT_PAGE.items[0]], total: 1 } }),
  });
  const user = userEvent.setup();
  renderApp("/audit");
  await user.type(await screen.findByLabelText("Action"), "auth.login");
  await user.click(screen.getByRole("button", { name: "Filter" }));
  expect(await screen.findByText("1–1 of 1")).toBeInTheDocument();
  expect(fetchMock.mock.calls.some(([url]) => url === filtered)).toBe(true);
});

test("filtering the audit log goes back to the first page", async () => {
  const filtered = "/api/audit?limit=50&offset=0&action=probe.0";
  const fetchMock = mockApi({
    "GET /api/audit?limit=50&offset=0": () => ({ status: 200, body: auditPage(0) }),
    "GET /api/audit?limit=50&offset=50": () => ({ status: 200, body: auditPage(50) }),
    [`GET ${filtered}`]: () => ({ status: 200, body: auditPage(0, 1) }),
  });
  const user = userEvent.setup();
  renderApp("/audit");
  await user.click(await screen.findByRole("button", { name: "Next" }));
  await screen.findByRole("cell", { name: "probe.50" });
  await user.type(screen.getByLabelText("Action"), "probe.0");
  await user.click(screen.getByRole("button", { name: "Filter" }));
  expect(await screen.findByText("1–1 of 1")).toBeInTheDocument();
  expect(fetchMock.mock.calls.some(([url]) => url === filtered)).toBe(true);
});

test("settings show gate progress", async () => {
  mockApi({});
  renderApp("/settings");
  expect(await screen.findByText(/0 of 6 done/)).toBeInTheDocument();
});

test("marking a gate item done without a note shows the server's reason", async () => {
  mockApi({
    "PUT /api/gate/G4": () => ({ status: 422, body: { detail: NOTE_REQUIRED } }),
  });
  const user = userEvent.setup();
  renderApp("/settings");
  const row = await findRowOf(G4.label);
  await user.click(within(row).getByRole("button", { name: "Mark done…" }));
  await user.type(within(row).getByLabelText("How was this confirmed?"), "   ");
  await user.click(within(row).getByRole("button", { name: "Save" }));
  expect(await within(row).findByRole("alert")).toHaveTextContent(NOTE_REQUIRED);
});

test("marking a gate item done sends the note and shows it", async () => {
  const fetchMock = mockApi(statefulGate());
  const user = userEvent.setup();
  renderApp("/settings");
  const row = await findRowOf(G4.label);
  await user.click(within(row).getByRole("button", { name: "Mark done…" }));
  await user.type(within(row).getByLabelText("How was this confirmed?"), "dig: all pass");
  await user.click(within(row).getByRole("button", { name: "Save" }));
  expect(await within(row).findByText(/dig: all pass/)).toBeInTheDocument();
  const put = fetchMock.mock.calls.find(([url, init]) => url === "/api/gate/G4" && init?.method === "PUT");
  expect(JSON.parse(String(put?.[1]?.body))).toEqual({ done: true, note: "dig: all pass" });
  expect(await screen.findByText(/1 of 6 done/)).toBeInTheDocument();
});

test("undoing a gate item sends done false with no note", async () => {
  const fetchMock = mockApi(statefulGate("dig: all pass"));
  const user = userEvent.setup();
  renderApp("/settings");
  const row = await findRowOf(G4.label);
  await user.click(await within(row).findByRole("button", { name: "Undo" }));
  expect(await within(row).findByRole("button", { name: "Mark done…" })).toBeInTheDocument();
  expect(within(row).queryByText(/dig: all pass/)).not.toBeInTheDocument();
  const put = fetchMock.mock.calls.find(([url, init]) => url === "/api/gate/G4" && init?.method === "PUT");
  expect(JSON.parse(String(put?.[1]?.body))).toEqual({ done: false, note: null });
});

test("opening the note form puts the cursor in the note", async () => {
  mockApi({});
  const user = userEvent.setup();
  renderApp("/settings");
  const row = await findRowOf(G4.label);
  await user.click(within(row).getByRole("button", { name: "Mark done…" }));
  expect(within(row).getByLabelText("How was this confirmed?")).toHaveFocus();
});

test("cancelling the note form returns to Mark done… and drops a stale error", async () => {
  mockApi({
    "PUT /api/gate/G4": () => ({ status: 422, body: { detail: NOTE_REQUIRED } }),
  });
  const user = userEvent.setup();
  renderApp("/settings");
  const row = await findRowOf(G4.label);
  await user.click(within(row).getByRole("button", { name: "Mark done…" }));
  await user.click(within(row).getByRole("button", { name: "Save" }));
  expect(await within(row).findByRole("alert")).toHaveTextContent(NOTE_REQUIRED);
  await user.click(within(row).getByRole("button", { name: "Cancel" }));
  expect(within(row).queryByLabelText("How was this confirmed?")).not.toBeInTheDocument();
  expect(within(row).queryByRole("alert")).not.toBeInTheDocument();
  expect(within(row).getByRole("button", { name: "Mark done…" })).toHaveFocus();
});

test("saving a gate note moves focus to Undo", async () => {
  mockApi(statefulGate());
  const user = userEvent.setup();
  renderApp("/settings");
  const row = await findRowOf(G4.label);
  await user.click(within(row).getByRole("button", { name: "Mark done…" }));
  await user.type(within(row).getByLabelText("How was this confirmed?"), "dig: all pass");
  await user.click(within(row).getByRole("button", { name: "Save" }));
  const undo = await within(row).findByRole("button", { name: "Undo" });
  await waitFor(() => expect(undo).toHaveFocus());
  expect(within(row).queryByLabelText("How was this confirmed?")).not.toBeInTheDocument();
});
