import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { ME, csrfHeaderOf, mockApi } from "./fetchMock";
import { renderApp } from "./utils";

const signedOut = () => ({ status: 401, body: { detail: "Not signed in." } });

test("a signed-out visit to / lands on the sign-in page", async () => {
  mockApi({ "GET /api/auth/me": signedOut });
  renderApp("/");
  expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
});

test("a wrong password shows the server's message and clears the password", async () => {
  mockApi({
    "GET /api/auth/me": signedOut,
    "POST /api/auth/login": () => ({ status: 401, body: { detail: "Wrong username or password." } }),
  });
  const user = userEvent.setup();
  renderApp("/login");
  await user.type(screen.getByLabelText("Username"), "admin");
  await user.type(screen.getByLabelText("Password"), "nope-nope-nope");
  await user.click(screen.getByRole("button", { name: "Sign in" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Wrong username or password.");
  expect(screen.getByLabelText("Password")).toHaveValue("");
  expect(screen.getByRole("heading", { name: "Sign in" })).toBeInTheDocument();
});

test("signing in opens the page you asked for", async () => {
  let signedIn = false;
  mockApi({
    "GET /api/auth/me": () => (signedIn ? { status: 200, body: ME } : signedOut()),
    "POST /api/auth/login": () => {
      signedIn = true;
      return { status: 200, body: ME };
    },
  });
  const user = userEvent.setup();
  renderApp("/");
  await user.type(await screen.findByLabelText("Username"), "admin");
  await user.type(screen.getByLabelText("Password"), "correct-horse-battery");
  await user.click(screen.getByRole("button", { name: "Sign in" }));
  expect(await screen.findByRole("heading", { name: "Overview" })).toBeInTheDocument();
});

test("signing out sends the CSRF token and returns to sign-in", async () => {
  const fetchMock = mockApi({ "POST /api/auth/logout": () => ({ status: 204 }) });
  const user = userEvent.setup();
  renderApp("/");
  await user.click(await screen.findByRole("button", { name: "Sign out" }));
  expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
  const logout = fetchMock.mock.calls.find(([url]) => url === "/api/auth/logout");
  expect(logout && csrfHeaderOf(logout)).toBe(ME.csrf_token);
});
