import fs from "node:fs";
import { expect, test } from "@playwright/test";
import { runJob } from "./jobs";

const password = process.env.E2E_ADMIN_PASSWORD;
const outbox = process.env.NOD_DRYRUN_OUTBOX;

const LEADS = 10;
const CAMPAIGN = "consulting-us-e2e";
const MAILBOX = "outreach@e2e-nod.example.com";
const TEST_TIMEOUT_MS = 180_000;
const MAX_SEND_PASSES = 20;
const SEND_PASS_PAUSE_MS = 1_000;

function emptyOutbox(directory: string): void {
  fs.mkdirSync(directory, { recursive: true });
  for (const name of fs.readdirSync(directory)) {
    if (name.endsWith(".eml")) fs.unlinkSync(`${directory}/${name}`);
  }
}

test("ten qualified leads go from qualified to sent in dry-run", async ({ page }) => {
  test.setTimeout(TEST_TIMEOUT_MS);
  if (!password) throw new Error("E2E_ADMIN_PASSWORD is not set");
  if (!outbox) throw new Error("NOD_DRYRUN_OUTBOX is not set");
  emptyOutbox(outbox);

  // 1. Sign in.
  await page.goto("/");
  await page.getByLabel("Username").fill("admin");
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();

  // 2. Settings: footer version 1.
  await page.getByRole("link", { name: "Settings" }).click();
  const footer = page.getByRole("region", { name: "Legal footer" });
  await footer.getByLabel("Company", { exact: true }).fill("Example Company LLC");
  await footer.getByLabel("Postal address").fill("100 Main St, Houston, TX 77002");
  await footer.getByLabel("Footer text", { exact: true }).fill("{company}, {postal_address}. Unsubscribe: {unsubscribe_url}");
  await footer.getByRole("button", { name: "Save new version" }).click();
  await expect(footer.getByText("Footer version saved.")).toBeVisible();

  // 3. Mailboxes: one dry-run mailbox, no spacing.
  await page.getByRole("link", { name: "Mailboxes" }).click();
  await page.getByLabel("Address", { exact: true }).fill(MAILBOX);
  await page.getByLabel("Display name", { exact: true }).fill("nod E2E");
  await page.getByLabel("Provider", { exact: true }).fill("dry_run");
  await page.getByLabel("Daily limit", { exact: true }).fill("30");
  await page.getByLabel("Spacing (minutes)", { exact: true }).fill("0");
  await page.getByLabel("Mode for the new mailbox", { exact: true }).selectOption("dry_run");
  await page.getByRole("button", { name: "Add mailbox" }).click();
  await expect(page.getByRole("heading", { name: MAILBOX })).toBeVisible();

  // 4. Campaigns: the seeded campaign sends from the new mailbox, open all day on all seven days, one step.
  await page.getByRole("link", { name: "Campaigns" }).click();
  const campaign = page.getByRole("region", { name: CAMPAIGN });
  await expect(campaign).toBeVisible();
  await campaign.getByRole("button", { name: "Edit campaign" }).click();
  const edit = campaign.getByRole("form", { name: `Edit ${CAMPAIGN}` });
  await edit.getByLabel("Mailbox", { exact: true }).selectOption({ label: MAILBOX });
  await edit.getByLabel("Window start", { exact: true }).fill("00:00");
  await edit.getByLabel("Window end", { exact: true }).fill("23:59");
  await edit.getByLabel("Sat", { exact: true }).check();
  await edit.getByLabel("Sun", { exact: true }).check();
  await edit.getByRole("button", { name: "Save campaign" }).click();
  await expect(edit).toBeHidden();
  await expect(campaign.getByText(MAILBOX)).toBeVisible();
  await campaign.getByRole("button", { name: "Edit sequence" }).click();
  await campaign.getByRole("button", { name: "Add step" }).click();
  const row = campaign.getByRole("group", { name: "Step row 1" });
  await row.getByLabel("Instructions", { exact: true }).fill("Short first email that opens with the open Staff Accountant role.");
  await campaign.getByRole("button", { name: "Save sequence" }).click();
  await expect(campaign.getByText("Sequence saved.")).toBeVisible();

  // 5. The worker jobs, one by one.
  expect(runJob("take_leads").created).toBe(LEADS);
  expect(runJob("find_contacts").found).toBe(LEADS);
  expect(runJob("draft").first).toBe(LEADS);
  expect(runJob("review").to_review).toBe(LEADS);

  // 6. Review: approve with the key, one card at a time.
  await page.getByRole("link", { name: "Review" }).click();
  await expect(page.getByText(`First emails ${LEADS} of 25`)).toBeVisible();
  const approveButtons = page.getByRole("button", { name: "Approve" });
  for (let remaining = LEADS; remaining > 0; remaining -= 1) {
    await expect(approveButtons).toHaveCount(remaining);
    await expect(page.locator("article[data-active]").getByRole("button", { name: "Approve" })).toBeVisible();
    await page.keyboard.press("a");
  }
  await expect(approveButtons).toHaveCount(0);

  // 7. Send: one or more passes until all ten are out.
  let sent = 0;
  for (let pass = 0; pass < MAX_SEND_PASSES && sent < LEADS; pass += 1) {
    sent += runJob("send").sent ?? 0;
    if (sent < LEADS) await page.waitForTimeout(SEND_PASS_PAUSE_MS);
  }
  expect(sent).toBe(LEADS);

  // 8. What the screens and the outbox show.
  await page.getByRole("link", { name: "Contacts" }).click();
  await expect(page.getByRole("cell", { name: "Sent (dry-run)", exact: true })).toHaveCount(LEADS);

  await page.getByRole("link", { name: "Results" }).click();
  const results = page.getByRole("table", { name: "Results by segment, variant and step" });
  await expect(results.locator("tbody tr")).toHaveCount(1);
  await expect(results.locator("tbody tr").first().getByRole("cell").nth(3)).toHaveText(String(LEADS));

  expect(fs.readdirSync(outbox).filter((name) => name.endsWith(".eml"))).toHaveLength(LEADS);
});
