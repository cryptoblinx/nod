import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import {
  CONTACT_ANA,
  CAMPAIGN,
  IMPORT_PREVIEW,
  IMPORT_ROWS,
  IMPORT_SHEET,
  REMOVED_PAGE,
  callsTo,
  csrfHeaderOf,
  mockApi,
} from "./fetchMock";
import { renderApp } from "./utils";

// The owner's own leads, uploaded as a sheet; and a contact he removes leaves the list but is kept.

const PAUSED_CAMPAIGN = { ...CAMPAIGN, id: 4, name: "accounting-us-a", status: "paused" };
const PREVIEW_URL = "/api/imports/preview?campaign_id=3";
const SAVE_URL = "/api/imports?campaign_id=3";
const sheetFile = () => new File(["company,state,reason,link\n"], "león leads.csv", { type: "text/csv" });

async function choose(user: ReturnType<typeof userEvent.setup>) {
  const form = await screen.findByRole("form", { name: "Import leads" });
  await user.selectOptions(await within(form).findByLabelText("Campaign"), "bookkeeping-q4");
  await user.upload(within(form).getByLabelText("Sheet (.xlsx or .csv)"), sheetFile());
  await user.click(within(form).getByRole("button", { name: "Preview" }));
}

test("Contacts leads to the import page, which offers the templates and names the columns", async () => {
  mockApi({});
  const user = userEvent.setup({ delay: null });
  renderApp("/contacts");
  await user.click(await screen.findByRole("link", { name: "Import leads" }));
  expect(await screen.findByRole("heading", { name: "Import leads", level: 1 })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Excel template" })).toHaveAttribute("href", "/api/imports/template");
  expect(screen.getByRole("link", { name: "CSV template" })).toHaveAttribute(
    "href",
    "/api/imports/template?format=csv",
  );
  expect(screen.getByText(/company, state, reason, link/)).toBeInTheDocument();
  expect(screen.getByText(/Rows become leads in the campaign you pick/)).toBeInTheDocument();
  expect(screen.getByText(/up to 2,000 rows/)).toBeInTheDocument();
  expect(await screen.findByText("No sheets uploaded yet.")).toBeInTheDocument();
});

test("the preview sends the file, groups the rows by verdict and saves nothing", async () => {
  const fetchMock = mockApi({ [`POST ${PREVIEW_URL}`]: () => ({ status: 200, body: IMPORT_PREVIEW }) });
  const user = userEvent.setup({ delay: null });
  renderApp("/contacts/import");
  await choose(user);

  const preview = await screen.findByRole("region", { name: "Preview of leads.csv" });
  expect(preview).toHaveTextContent("2 of 5 rows will be imported into bookkeeping-q4.");
  const [call] = callsTo(fetchMock, "POST", PREVIEW_URL);
  const init = call[1] as RequestInit;
  expect(init.body).toBeInstanceOf(File);
  expect(csrfHeaderOf(call)).toBe("csrf-token-123");
  const headers = new Headers(init.headers);
  expect(headers.get("X-Filename")).toBe("le%C3%B3n%20leads.csv");
  expect(headers.get("Content-Type")).toBe("application/octet-stream");

  expect(within(preview).getByText("Will be imported (2)")).toBeInTheDocument();
  expect(within(preview).getByText("Already a lead (1)")).toBeInTheDocument();
  expect(within(preview).getByText("No link (1)")).toBeInTheDocument();
  expect(within(preview).getByText("a_new_verdict (1)")).toBeInTheDocument(); // a new verdict still shows
  const known = within(preview).getByRole("group", { name: "Already a lead (1)" });
  expect(known).toHaveTextContent("Brandco Accounting");
  expect(known).toHaveTextContent("discarded: hard_bounce");
  expect(known).toHaveTextContent("Row 4");
  expect(callsTo(fetchMock, "POST", SAVE_URL)).toHaveLength(0);
});

test("confirming saves the sheet, says the rows are leads now and lists it", async () => {
  let saved = false;
  const fetchMock = mockApi({
    [`POST ${PREVIEW_URL}`]: () => ({ status: 200, body: IMPORT_PREVIEW }),
    [`POST ${SAVE_URL}`]: () => {
      saved = true;
      return { status: 201, body: { ...IMPORT_SHEET, filename: "leads.csv", sheet_rows: 5, saved_rows: 2 } };
    },
    "GET /api/imports": () => ({ status: 200, body: saved ? [IMPORT_SHEET] : [] }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/contacts/import");
  await choose(user);
  const preview = await screen.findByRole("region", { name: "Preview of leads.csv" });
  await user.click(within(preview).getByRole("button", { name: "Import 2 rows" }));

  expect(await screen.findByText(/Saved 2 rows from leads\.csv/)).toHaveTextContent(
    "Saved 2 rows from leads.csv. They are leads in the campaign now; nod takes them on its next pass.",
  );
  const [call] = callsTo(fetchMock, "POST", SAVE_URL);
  expect((call[1] as RequestInit).body).toBeInstanceOf(File);
  expect(screen.queryByRole("region", { name: "Preview of leads.csv" })).not.toBeInTheDocument();
  const sheets = await screen.findByRole("region", { name: "Uploaded sheets" });
  expect(await within(sheets).findByText("mis leads.xlsx")).toBeInTheDocument();
});

test("while the sheet is being saved nothing can be changed, and afterwards a new file is needed", async () => {
  let finish: (response: { status: number; body: unknown }) => void = () => {};
  mockApi({
    "GET /api/campaigns": () => ({ status: 200, body: [CAMPAIGN, PAUSED_CAMPAIGN] }),
    [`POST ${PREVIEW_URL}`]: () => ({ status: 200, body: IMPORT_PREVIEW }),
    [`POST ${SAVE_URL}`]: () => new Promise((resolve) => (finish = resolve)),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/contacts/import");
  await choose(user);
  const preview = await screen.findByRole("region", { name: "Preview of leads.csv" });
  await user.click(within(preview).getByRole("button", { name: "Import 2 rows" }));

  await waitFor(() => expect(screen.getByLabelText("Campaign")).toBeDisabled());
  expect(screen.getByLabelText("Sheet (.xlsx or .csv)")).toBeDisabled();
  expect(within(preview).getByRole("button", { name: "Cancel" })).toBeDisabled();
  expect(within(preview).getByRole("button", { name: "Import 2 rows" })).toBeDisabled();

  finish({ status: 201, body: { ...IMPORT_SHEET, filename: "leads.csv", saved_rows: 2 } });
  expect(await screen.findByText(/Saved 2 rows from leads.csv/)).toBeInTheDocument();
  // The file is forgotten: the same sheet cannot be sent again by pressing Preview once more.
  expect(screen.getByLabelText("Sheet (.xlsx or .csv)")).toHaveValue("");
  expect(screen.getByRole("button", { name: "Preview" })).toBeDisabled();
  // Choosing again starts a new import: the old message goes.
  await user.selectOptions(screen.getByLabelText("Campaign"), "accounting-us-a");
  expect(screen.queryByText(/Saved 2 rows/)).not.toBeInTheDocument();
});

test("choosing another file or campaign takes the old preview away", async () => {
  mockApi({ [`POST ${PREVIEW_URL}`]: () => ({ status: 200, body: IMPORT_PREVIEW }) });
  const user = userEvent.setup({ delay: null });
  renderApp("/contacts/import");
  await choose(user);
  await screen.findByRole("region", { name: "Preview of leads.csv" });
  await user.upload(screen.getByLabelText("Sheet (.xlsx or .csv)"), sheetFile());
  expect(screen.queryByRole("region", { name: "Preview of leads.csv" })).not.toBeInTheDocument();
});

test("a sheet with nothing to import cannot be confirmed, and a refused file says why", async () => {
  let refuse = false;
  mockApi({
    [`POST ${PREVIEW_URL}`]: () =>
      refuse
        ? { status: 422, body: { detail: "This sheet is missing columns: link, reason." } }
        : { status: 200, body: { ...IMPORT_PREVIEW, entering: 0, groups: IMPORT_PREVIEW.groups.slice(1) } },
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/contacts/import");
  await choose(user);
  const preview = await screen.findByRole("region", { name: "Preview of leads.csv" });
  expect(preview).toHaveTextContent("No row of this sheet can be imported.");
  expect(within(preview).queryByRole("button", { name: /Import/ })).not.toBeInTheDocument();

  refuse = true;
  await user.click(screen.getByRole("button", { name: "Preview" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("This sheet is missing columns: link, reason.");
  expect(screen.queryByRole("region", { name: "Preview of leads.csv" })).not.toBeInTheDocument();
});

test("the page warns when the chosen campaign is paused", async () => {
  mockApi({ "GET /api/campaigns": () => ({ status: 200, body: [CAMPAIGN, PAUSED_CAMPAIGN] }) });
  const user = userEvent.setup({ delay: null });
  renderApp("/contacts/import");
  const form = await screen.findByRole("form", { name: "Import leads" });
  expect(within(form).getByRole("button", { name: "Preview" })).toBeDisabled();
  await user.selectOptions(await within(form).findByLabelText("Campaign"), "accounting-us-a");
  expect(within(form).getByText(/accounting-us-a is paused/)).toBeInTheDocument();
});

test("each uploaded sheet shows how far it got, and its rows on request", async () => {
  mockApi({
    "GET /api/imports": () => ({ status: 200, body: [IMPORT_SHEET] }),
    "GET /api/imports/4/rows": () => ({ status: 200, body: IMPORT_ROWS }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/contacts/import");
  const sheets = await screen.findByRole("region", { name: "Uploaded sheets" });
  const row = (await within(sheets).findByText("mis leads.xlsx")).closest("tr") as HTMLElement;
  const cells = within(row).getAllByRole("cell").map((cell) => cell.textContent);
  // file, campaign, uploaded, rows saved, lead created (3), contact ready (1), already a lead (2), discarded (1)
  expect(cells.slice(0, 2)).toEqual(["mis leads.xlsx", "bookkeeping-q4"]);
  expect(cells.slice(3, 8)).toEqual(["7 of 9", "3", "1", "2", "1"]);

  await user.click(within(row).getByRole("button", { name: "Show rows of mis leads.xlsx" }));
  const rows = await screen.findByRole("region", { name: "Rows of mis leads.xlsx" });
  expect(rows).toHaveTextContent("Lead created, waiting for nod");
  expect(rows).toHaveTextContent("Discarded: hard_bounce");
  expect(rows).toHaveTextContent("Lead created, its contact is ready");
  expect(rows).toHaveTextContent("Contact added");
  // A discarded lead never gets its contact: the row must not promise one.
  const discarded = within(rows).getByText("Lago Tax").closest("tr") as HTMLElement;
  expect(discarded).toHaveTextContent("Not added: the lead did not get through");
  expect(within(rows).queryByText("Added when nod takes the lead")).not.toBeInTheDocument();
  expect(rows).toHaveTextContent("Contact not added: the address is on the suppression list");
  await user.click(within(row).getByRole("button", { name: "Hide rows of mis leads.xlsx" }));
  expect(screen.queryByRole("region", { name: "Rows of mis leads.xlsx" })).not.toBeInTheDocument();
});

// --- Contacts: Remove ------------------------------------------------------------------------

test("a contact is removed only after a confirmation that says it is kept", async () => {
  const fetchMock = mockApi({
    "GET /api/contacts?limit=50&offset=0": () => ({
      status: 200,
      body: { items: [CONTACT_ANA], total: 1, limit: 50, offset: 0 },
    }),
    "POST /api/contacts/1/reject": () => ({ status: 200, body: { ...CONTACT_ANA, status: "rejected" } }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/contacts");
  const block = await screen.findByRole("region", { name: "Brandco Accounting" });
  await user.click(within(block).getByRole("button", { name: "Remove Ana Brandt" }));
  expect(callsTo(fetchMock, "POST", "/api/contacts/1/reject")).toHaveLength(0);
  const confirm = within(block).getByRole("group", { name: "Confirm remove of Ana Brandt" });
  expect(confirm).toHaveTextContent("any email to them that has not left is discarded");
  expect(confirm).toHaveTextContent("It is kept under Show removed");
  await user.click(within(confirm).getByRole("button", { name: "Yes, remove" }));
  await waitFor(() => expect(callsTo(fetchMock, "POST", "/api/contacts/1/reject")).toHaveLength(1));
});

test("Show removed lists the removed contacts with when and by whom, and nothing to do on them", async () => {
  const fetchMock = mockApi({
    "GET /api/contacts?limit=50&offset=0&status=rejected": () => ({ status: 200, body: REMOVED_PAGE }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/contacts");
  await screen.findByRole("region", { name: "Brandco Accounting" });
  expect(screen.queryByText("Rob Stone")).not.toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Show removed" }));
  // The list is replaced when the removed page arrives: find the person first, then their block.
  expect(await screen.findByText("Rob Stone")).toBeInTheDocument();
  const block = screen.getByRole("region", { name: "Brandco Accounting" });
  expect(callsTo(fetchMock, "GET", "/api/contacts?limit=50&offset=0&status=rejected")).toHaveLength(1);
  expect(within(block).getByText("Removed")).toBeInTheDocument();
  expect(within(block).getByText(/Removed on .*2026.* by admin/)).toBeInTheDocument();
  expect(within(block).getByText("Discarded")).toBeInTheDocument();
  expect(within(block).queryByRole("button", { name: /Edit|Remove Rob/ })).not.toBeInTheDocument();
});
