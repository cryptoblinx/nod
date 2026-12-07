import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { CONTROL_ACTIVE, ME, STATUS_OK, csrfHeaderOf, mockApi } from "./fetchMock";
import { renderApp } from "./utils";

test("a fresh heartbeat shows the worker running", async () => {
  mockApi({});
  renderApp("/");
  expect(await screen.findByText("Running")).toBeInTheDocument();
  expect(screen.queryByText(/hasn't checked in/)).not.toBeInTheDocument();
});

test("a stale heartbeat raises a banner", async () => {
  mockApi({
    "GET /api/system/status": () => ({
      status: 200,
      body: { ...STATUS_OK, worker: { last_tick_at: null, stale: true } },
    }),
  });
  renderApp("/");
  expect(await screen.findByRole("alert")).toHaveTextContent("The worker hasn't checked in yet.");
  expect(screen.getByText("Not running")).toBeInTheDocument();
});

test("pausing is one click and sends the CSRF token", async () => {
  let paused = false;
  const fetchMock = mockApi({
    "GET /api/control": () => ({ status: 200, body: { global_pause: paused, global_pause_reason: null } }),
    "POST /api/control/pause": () => {
      paused = true;
      return { status: 200, body: { global_pause: true, global_pause_reason: null } };
    },
  });
  const user = userEvent.setup();
  renderApp("/");
  await user.click(await screen.findByRole("button", { name: "Pause all sending" }));
  expect(await screen.findByText("Sending paused")).toBeInTheDocument();
  const call = fetchMock.mock.calls.find(([url]) => url === "/api/control/pause");
  expect(call && csrfHeaderOf(call)).toBe(ME.csrf_token);
});

test("resuming asks for confirmation first", async () => {
  let paused = true;
  const fetchMock = mockApi({
    "GET /api/control": () => ({
      status: 200,
      body: { global_pause: paused, global_pause_reason: paused ? "bounce spike" : null },
    }),
    "POST /api/control/resume": () => {
      paused = false;
      return { status: 200, body: CONTROL_ACTIVE };
    },
  });
  const user = userEvent.setup();
  renderApp("/");
  expect(await screen.findByText("bounce spike")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Resume…" }));
  expect(fetchMock.mock.calls.some(([url]) => url === "/api/control/resume")).toBe(false);
  await user.click(screen.getByRole("button", { name: "Yes, resume" }));
  expect(await screen.findByRole("button", { name: "Pause all sending" })).toBeInTheDocument();
});

test("a failed pause is reported, not swallowed", async () => {
  mockApi({
    "POST /api/control/pause": () => ({
      status: 403,
      body: { detail: "Security check failed. Reload the page and try again." },
    }),
  });
  const user = userEvent.setup();
  renderApp("/");
  await user.click(await screen.findByRole("button", { name: "Pause all sending" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Security check failed");
});

test("an expired session on any screen sends you back to sign-in", async () => {
  mockApi({ "GET /api/system/status": () => ({ status: 401, body: { detail: "Not signed in." } }) });
  renderApp("/");
  expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
});

test("overview lists the worker jobs and marks a failed one", async () => {
  mockApi({
    "GET /api/system/jobs": () => ({
      status: 200,
      body: [
        { name: "take_leads", last_started_at: null, last_finished_at: null, last_ok: null, last_error: null },
        {
          name: "inbox",
          last_started_at: "2026-11-03T09:00:00Z",
          last_finished_at: "2026-11-03T09:00:05Z",
          last_ok: true,
          last_error: null,
        },
        {
          name: "send",
          last_started_at: "2026-11-03T09:01:00Z",
          last_finished_at: "2026-11-03T09:01:02Z",
          last_ok: false,
          last_error: "smtp_down",
        },
      ],
    }),
  });
  renderApp("/");
  const table = await screen.findByRole("table", { name: "Worker jobs" });
  const rows = within(table).getAllByRole("row");
  expect(rows).toHaveLength(4);
  expect(rows[1]).toHaveTextContent("take_leads");
  expect(rows[1]).toHaveTextContent("Never");
  expect(within(rows[1]).getAllByRole("cell")[2]).toHaveTextContent("\u2014");
  expect(rows[2]).toHaveTextContent("OK");
  expect(rows[2]).not.toHaveClass("alert-warn");
  expect(rows[3]).toHaveTextContent("Failed");
  expect(rows[3]).toHaveTextContent("smtp_down");
  expect(rows[3]).toHaveClass("alert-warn");
});

test("a failing jobs endpoint says so instead of hiding the table silently", async () => {
  mockApi({ "GET /api/system/jobs": () => ({ status: 500, body: { detail: "Jobs are unavailable." } }) });
  renderApp("/");
  expect(await screen.findByText("Jobs are unavailable.")).toHaveAttribute("role", "alert");
  expect(screen.queryByRole("table", { name: "Worker jobs" })).not.toBeInTheDocument();
});
