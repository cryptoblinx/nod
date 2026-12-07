import { screen, within } from "@testing-library/react";
import { expect, test } from "vitest";
import { mockApi } from "./fetchMock";
import { renderApp } from "./utils";

test("the header links to every new screen", async () => {
  mockApi({});
  renderApp("/");
  const nav = await screen.findByRole("navigation", { name: "Main" });
  const hrefs = Object.fromEntries(
    within(nav).getAllByRole("link").map((link) => [link.textContent, link.getAttribute("href")]),
  );
  expect(hrefs).toMatchObject({
    Review: "/review",
    Autonomy: "/autonomy",
    Lessons: "/lessons",
    Contacts: "/contacts",
    Campaigns: "/campaigns",
    Mailboxes: "/mailboxes",
    Suppression: "/suppression",
    Results: "/results",
  });
});
