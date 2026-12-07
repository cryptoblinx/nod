import { expect, test } from "@playwright/test";

const password = process.env.E2E_ADMIN_PASSWORD;

test("sign in, pause, see it audited, resume, sign out", async ({ page }) => {
  if (!password) throw new Error("E2E_ADMIN_PASSWORD is not set");

  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();

  await page.getByLabel("Username").fill("admin");
  await page.getByLabel("Password").fill("definitely-the-wrong-password");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("alert")).toHaveText("Wrong username or password.");

  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();

  await page.getByRole("button", { name: "Pause all sending" }).click();
  await expect(page.getByText("Sending paused")).toBeVisible();

  await page.getByRole("link", { name: "Audit log" }).click();
  // The log is newest-first: the top row must be THIS run's pause. Matching any row would also pass
  // on a pause left by an earlier run, and fail (strict mode) when two runs share a database.
  const newestEvent = page.locator("tbody tr").first();
  await expect(newestEvent.getByRole("cell", { name: "control.global_pause", exact: true })).toBeVisible();

  await page.getByRole("button", { name: "Resume…" }).click();
  await page.getByRole("button", { name: "Yes, resume" }).click();
  await expect(page.getByRole("button", { name: "Pause all sending" })).toBeVisible();

  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
});
