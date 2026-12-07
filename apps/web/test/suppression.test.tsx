import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { SUPPRESSION_PAGE, bodyOf, callsTo, mockApi } from "./fetchMock";
import { renderApp } from "./utils";

test("suppression import reports added, existing and invalid", async () => {
  const fetchMock = mockApi({
    "POST /api/suppression/import": () => ({ status: 200, body: { added: 2, existing: 1, invalid: 3 } }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/suppression");
  await screen.findByText("blocked.example.com");
  await user.type(
    screen.getByLabelText("Import (one address or domain per line)"),
    "a@one.example.com{enter}two.example.com{enter}not valid",
  );
  await user.click(screen.getByRole("button", { name: "Import" }));

  const result = await screen.findByRole("status", { name: "Import result" });
  expect(within(result).getByText("Added")).toBeInTheDocument();
  expect(result).toHaveTextContent("Added 2");
  expect(result).toHaveTextContent("Existing 1");
  expect(result).toHaveTextContent("Invalid 3");
  expect(bodyOf(callsTo(fetchMock, "POST", "/api/suppression/import")[0])).toEqual({
    text: "a@one.example.com\ntwo.example.com\nnot valid",
  });
  await waitFor(() => expect(callsTo(fetchMock, "GET", "/api/suppression?limit=50&offset=0").length).toBeGreaterThan(1));
});

test("an import the server refuses shows why", async () => {
  mockApi({
    "POST /api/suppression/import": () => ({ status: 422, body: { detail: "Too many lines in one import." } }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/suppression");
  await screen.findByText("blocked.example.com");
  await user.type(screen.getByLabelText("Import (one address or domain per line)"), "x@one.example.com");
  await user.click(screen.getByRole("button", { name: "Import" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Too many lines in one import.");
});

test("one value can be added by hand and a refused one shows why", async () => {
  let refuse = true;
  const fetchMock = mockApi({
    "POST /api/suppression": () =>
      refuse
        ? { status: 422, body: { detail: "Enter a valid email address or domain." } }
        : { status: 200, body: SUPPRESSION_PAGE.items[0] },
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/suppression");
  await screen.findByText("blocked.example.com");
  await user.type(screen.getByLabelText("Address or domain"), "nonsense");
  await user.click(screen.getByRole("button", { name: "Add" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Enter a valid email address or domain.");

  refuse = false;
  await user.clear(screen.getByLabelText("Address or domain"));
  await user.type(screen.getByLabelText("Address or domain"), "blocked.example.com");
  await user.click(screen.getByRole("button", { name: "Add" }));
  await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  expect(bodyOf(callsTo(fetchMock, "POST", "/api/suppression")[1])).toEqual({ value: "blocked.example.com" });
  expect(screen.getByLabelText("Address or domain")).toHaveValue("");
});

test("the search box filters the list", async () => {
  const fetchMock = mockApi({
    "GET /api/suppression?limit=50&offset=0&q=gone": () => ({
      status: 200,
      body: { ...SUPPRESSION_PAGE, items: [SUPPRESSION_PAGE.items[1]], total: 1 },
    }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/suppression");
  expect(await screen.findByText("blocked.example.com")).toBeInTheDocument();
  expect(screen.getByText("gone@brandco.example.com")).toBeInTheDocument();
  await user.type(screen.getByLabelText("Search"), "gone");
  await user.click(screen.getByRole("button", { name: "Search" }));
  await waitFor(() => expect(screen.queryByText("blocked.example.com")).not.toBeInTheDocument());
  expect(screen.getByText("gone@brandco.example.com")).toBeInTheDocument();
  expect(callsTo(fetchMock, "GET", "/api/suppression?limit=50&offset=0&q=gone")).toHaveLength(1);
});
