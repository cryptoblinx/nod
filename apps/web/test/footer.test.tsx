import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { FOOTER_V1, bodyOf, callsTo, mockApi } from "./fetchMock";
import { renderApp } from "./utils";

const panel = () => screen.findByRole("region", { name: "Legal footer" });
const ADDRESS_LABEL = /^Postal address \(leave empty to use the configured one\)$/;
const FULL_TEXT = "{company}, {postal_address}. Unsubscribe: {unsubscribe_url}";

test("the settings screen shows the footer version in force", async () => {
  mockApi({
    "GET /api/footers": () => ({ status: 200, body: [{ ...FOOTER_V1, version: 2 }, FOOTER_V1] }),
  });
  renderApp("/settings");
  const footer = await panel();
  expect(await within(footer).findByText("Version 2")).toBeInTheDocument();
  expect(within(footer).getByText("Sample Media LLC")).toBeInTheDocument();
  expect(within(footer).getByText("1 Example Street, Sample City")).toBeInTheDocument();
  expect(within(footer).getByText(/Each message already drafted goes out with the version it was approved with/)).toBeInTheDocument();
});

test("with no footer yet the panel says so", async () => {
  mockApi({ "GET /api/footers": () => ({ status: 200, body: [] }) });
  renderApp("/settings");
  expect(await within(await panel()).findByText("No footer version has been saved yet.")).toBeInTheDocument();
});

test("a new footer version needs the three placeholders", async () => {
  const fetchMock = mockApi({
    "POST /api/footers": () => ({ status: 201, body: { ...FOOTER_V1, version: 2 } }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/settings");
  const footer = await panel();
  await user.clear(await within(footer).findByLabelText("Company"));
  await user.clear(within(footer).getByLabelText(ADDRESS_LABEL));
  const submit = within(footer).getByRole("button", { name: "Save new version" });
  await user.clear(within(footer).getByLabelText("Footer text"));
  expect(submit).toBeDisabled();

  await user.type(within(footer).getByLabelText("Company"), "Example Company LLC");
  await user.type(within(footer).getByLabelText(ADDRESS_LABEL), "100 Main St, Houston, TX 77002");
  const text = within(footer).getByLabelText("Footer text");
  await user.click(text);
  await user.paste("{company}, {postal_address}");
  expect(submit).toBeDisabled();
  expect(within(footer).getByText("The text still needs {unsubscribe_url}.")).toBeInTheDocument();

  await user.click(text);
  await user.paste(". Unsubscribe: {unsubscribe_url}");
  expect(submit).toBeEnabled();
  await user.click(submit);

  expect(await within(footer).findByText("Footer version saved.")).toBeInTheDocument();
  expect(bodyOf(callsTo(fetchMock, "POST", "/api/footers")[0])).toEqual({
    company: "Example Company LLC",
    postal_address: "100 Main St, Houston, TX 77002",
    body: "{company}, {postal_address}. Unsubscribe: {unsubscribe_url}",
  });
});

test("a footer the server refuses shows its reason as it is", async () => {
  mockApi({
    "POST /api/footers": () => ({ status: 422, body: { detail: "The footer needs a postal address." } }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/settings");
  const footer = await panel();
  await user.type(await within(footer).findByLabelText(ADDRESS_LABEL), "100 Main St, Houston, TX 77002");
  await user.click(within(footer).getByRole("button", { name: "Save new version" }));
  expect(await within(footer).findByRole("alert")).toHaveTextContent("The footer needs a postal address.");
});

test("an empty postal address is not sent, so the server uses NOD_POSTAL_ADDRESS", async () => {
  const fetchMock = mockApi({
    "POST /api/footers": () => ({ status: 201, body: { ...FOOTER_V1, version: 2 } }),
  });
  const user = userEvent.setup({ delay: null });
  renderApp("/settings");
  const footer = await panel();
  const company = await within(footer).findByLabelText("Company");
  const submit = within(footer).getByRole("button", { name: "Save new version" });
  await user.clear(company);
  await user.type(company, "Example Company LLC");
  await user.clear(within(footer).getByLabelText(ADDRESS_LABEL));
  await user.clear(within(footer).getByLabelText("Footer text"));
  await user.click(within(footer).getByLabelText("Footer text"));
  await user.paste(FULL_TEXT);
  expect(within(footer).getByText("100 Main Street, Miami, FL 33101")).toBeInTheDocument();
  expect(submit).toBeEnabled();
  await user.click(submit);

  expect(await within(footer).findByText("Footer version saved.")).toBeInTheDocument();
  const body = bodyOf(callsTo(fetchMock, "POST", "/api/footers")[0]);
  expect(body).toEqual({ company: "Example Company LLC", body: FULL_TEXT });
  expect(body).not.toHaveProperty("postal_address");
});

test("the form starts from the version in force, so nothing is lost by retyping it", async () => {
  mockApi({});
  renderApp("/settings");
  const footer = await panel();
  expect(await within(footer).findByLabelText("Company")).toHaveValue(FOOTER_V1.company);
  expect(within(footer).getByLabelText("Footer text")).toHaveValue(FOOTER_V1.body);
  // Version 1 has its own address, not the configured one, so the field keeps it.
  expect(within(footer).getByLabelText(ADDRESS_LABEL)).toHaveValue(FOOTER_V1.postal_address);
});

test("a setting name or a bare ZIP is refused before saving", async () => {
  const fetchMock = mockApi({});
  const user = userEvent.setup({ delay: null });
  renderApp("/settings");
  const footer = await panel();
  const address = await within(footer).findByLabelText(ADDRESS_LABEL);
  const submit = within(footer).getByRole("button", { name: "Save new version" });

  await user.clear(address);
  await user.type(address, "NOD_POSTAL_ADDRESS");
  expect(within(footer).getByText(/That is the name of a setting, not an address/)).toBeInTheDocument();
  expect(submit).toBeDisabled();

  await user.clear(address);
  await user.type(address, "46009");
  expect(within(footer).getByText(/Write the full address with street and ZIP/)).toBeInTheDocument();
  expect(submit).toBeDisabled();
  expect(callsTo(fetchMock, "POST", "/api/footers")).toHaveLength(0);
});

test("a bare unsubscribe link is flagged and the preview shows the footer as it will read", async () => {
  mockApi({});
  const user = userEvent.setup({ delay: null });
  renderApp("/settings");
  const footer = await panel();
  const text = await within(footer).findByLabelText("Footer text");
  await user.clear(text);
  await user.click(text);
  await user.paste("{company}, {postal_address}.\n{unsubscribe_url}");
  expect(within(footer).getByText(/Put words next to the unsubscribe link/)).toBeInTheDocument();
  expect(within(footer).getByRole("button", { name: "Save new version" })).toBeDisabled();

  await user.clear(text);
  await user.click(text);
  await user.paste("{company}, {postal_address}.\nTo stop these emails: {unsubscribe_url}");
  const preview = within(footer).getByText(/What the recipient reads/).closest("figure") as HTMLElement;
  expect(preview).toHaveTextContent(`${FOOTER_V1.company}, ${FOOTER_V1.postal_address}.`);
  expect(preview).toHaveTextContent("To stop these emails: https://<your public address>/u/…");
  expect(within(footer).getByRole("button", { name: "Save new version" })).toBeEnabled();
});

test("a version in force with a bad address is flagged", async () => {
  mockApi({
    "GET /api/footers": () => ({ status: 200, body: [{ ...FOOTER_V1, version: 2, postal_address: "46009" }] }),
  });
  renderApp("/settings");
  const footer = await panel();
  expect(await within(footer).findByText(/Not a full address: save a new version/)).toBeInTheDocument();
});
