import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { POLL_MS } from "../src/api/control";
import { CONTROL_ACTIVE, type MockResponse, mockApi } from "./fetchMock";
import { renderApp } from "./utils";

const PAUSED = { global_pause: true, global_pause_reason: null };
const SERVER_ERROR = { status: 500, body: { detail: "Server error." } };
const FORBIDDEN = { status: 403, body: { detail: "Security check failed." } };

afterEach(() => {
  vi.useRealTimers();
});

/** Fake clock that still ticks, so Testing Library's own waiting keeps working. */
function useTickingClock() {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  return userEvent.setup({ advanceTimers: (ms) => vi.advanceTimersByTime(ms) });
}

async function waitForNextPoll() {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(POLL_MS + 1_000);
  });
}

/** A control endpoint with memory, like the server: pause and resume change what GET returns. */
function statefulControl(initial: { global_pause: boolean; global_pause_reason: string | null }) {
  const server = { state: initial };
  const routes = {
    "GET /api/control": () => ({ status: 200, body: server.state }),
    "POST /api/control/pause": () => {
      server.state = PAUSED;
      return { status: 200, body: server.state };
    },
    "POST /api/control/resume": () => {
      server.state = CONTROL_ACTIVE;
      return { status: 200, body: server.state };
    },
  };
  return { server, routes };
}

test("a pause set elsewhere reaches the header without any click", async () => {
  useTickingClock();
  const { server, routes } = statefulControl(CONTROL_ACTIVE);
  mockApi(routes);
  renderApp("/");
  await screen.findByRole("button", { name: "Pause all sending" });
  server.state = PAUSED;
  await waitForNextPoll();
  expect(await screen.findByText("Sending paused")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Pause all sending" })).not.toBeInTheDocument();
});

test("a failed pause re-reads the pause state from the server", async () => {
  let reads = 0;
  mockApi({
    "GET /api/control": () => {
      reads += 1;
      return { status: 200, body: CONTROL_ACTIVE };
    },
    "POST /api/control/pause": () => SERVER_ERROR,
  });
  const user = userEvent.setup();
  renderApp("/");
  await user.click(await screen.findByRole("button", { name: "Pause all sending" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Server error.");
  await waitFor(() => expect(reads).toBe(2));
});

test("a later pause never opens straight onto Yes, resume", async () => {
  const user = useTickingClock();
  const { server, routes } = statefulControl(PAUSED);
  mockApi(routes);
  renderApp("/");
  await user.click(await screen.findByRole("button", { name: "Resume…" }));
  expect(screen.getByRole("button", { name: "Yes, resume" })).toBeInTheDocument();

  server.state = CONTROL_ACTIVE;
  await waitForNextPoll();
  expect(await screen.findByRole("button", { name: "Pause all sending" })).toBeInTheDocument();

  server.state = PAUSED;
  await waitForNextPoll();
  expect(await screen.findByRole("button", { name: "Resume…" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Yes, resume" })).not.toBeInTheDocument();
});

test("a failed control load keeps the kill switch and says what went wrong", async () => {
  mockApi({ "GET /api/control": () => SERVER_ERROR });
  renderApp("/");
  expect(await screen.findByRole("button", { name: "Pause all sending" })).toBeEnabled();
  expect(await screen.findByRole("alert")).toHaveTextContent("Couldn't load the pause state.");
  expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
  const sendingCard = screen.getByRole("heading", { name: "Sending" }).closest("article");
  expect(sendingCard).toHaveTextContent("Couldn't load the pause state.");
  expect(sendingCard).not.toHaveTextContent("…");
});

test("Retry reads the pause state again and moves on when it works", async () => {
  let reads = 0;
  mockApi({
    "GET /api/control": () => {
      reads += 1;
      return reads === 1 ? SERVER_ERROR : { status: 200, body: PAUSED };
    },
  });
  const user = userEvent.setup();
  renderApp("/");
  await user.click(await screen.findByRole("button", { name: "Retry" }));
  expect(await screen.findByText("Sending paused")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(reads).toBe(2);
  await waitFor(() => expect(screen.getByRole("button", { name: "Resume…" })).toHaveFocus());
});

test("while the pause state loads, a disabled button holds the place", async () => {
  mockApi({ "GET /api/control": () => new Promise<MockResponse>(() => undefined) });
  renderApp("/");
  expect(await screen.findByRole("button", { name: /pause all sending/i })).toBeDisabled();
});

test("focus moves to the control that replaces the one just used", async () => {
  const { routes } = statefulControl(CONTROL_ACTIVE);
  mockApi(routes);
  const user = userEvent.setup();
  renderApp("/");

  await user.click(await screen.findByRole("button", { name: "Pause all sending" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Resume…" })).toHaveFocus());

  await user.click(screen.getByRole("button", { name: "Resume…" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Yes, resume" })).toHaveFocus());

  await user.click(screen.getByRole("button", { name: "Cancel" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Resume…" })).toHaveFocus());

  await user.click(screen.getByRole("button", { name: "Resume…" }));
  await user.click(screen.getByRole("button", { name: "Yes, resume" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Pause all sending" })).toHaveFocus());
});

test("a background refresh never steals focus", async () => {
  useTickingClock();
  const { server, routes } = statefulControl(CONTROL_ACTIVE);
  mockApi(routes);
  renderApp("/");
  await screen.findByRole("button", { name: "Pause all sending" });
  const signOut = screen.getByRole("button", { name: "Sign out" });
  signOut.focus();

  server.state = PAUSED;
  await waitForNextPoll();
  expect(await screen.findByRole("button", { name: "Resume…" })).toBeInTheDocument();
  await act(async () => {
    await vi.advanceTimersByTimeAsync(200);
  });
  expect(signOut).toHaveFocus();
});

test("the paused badge is announced from a live region that was already on the page", async () => {
  useTickingClock();
  const { server, routes } = statefulControl(CONTROL_ACTIVE);
  mockApi(routes);
  renderApp("/");
  const region = await screen.findByRole("status");
  expect(region).toBeEmptyDOMElement();

  server.state = PAUSED;
  await waitForNextPoll();
  expect(await within(region).findByText("Sending paused")).toBeInTheDocument();
});

test("cancelling clears the message from a failed resume", async () => {
  mockApi({
    "GET /api/control": () => ({ status: 200, body: PAUSED }),
    "POST /api/control/resume": () => FORBIDDEN,
  });
  const user = userEvent.setup();
  renderApp("/");
  await user.click(await screen.findByRole("button", { name: "Resume…" }));
  await user.click(screen.getByRole("button", { name: "Yes, resume" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Security check failed.");

  await user.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("a pause error does not linger once the state has moved on", async () => {
  const user = useTickingClock();
  const { server, routes } = statefulControl(CONTROL_ACTIVE);
  mockApi({ ...routes, "POST /api/control/pause": () => FORBIDDEN });
  renderApp("/");
  await user.click(await screen.findByRole("button", { name: "Pause all sending" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Security check failed.");

  server.state = PAUSED;
  await waitForNextPoll();
  expect(await screen.findByText("Sending paused")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});
