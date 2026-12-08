import { expect, test } from "@playwright/test";
import { startRun, waitForApproval } from "./helpers";

// specs/011 AC10: paste text → approval with an edit → done → the entry in the tracker; quick check → write.

test("paste an offer, edit the message, approve, find it in the tracker", async ({ page }) => {
  await startRun(page, "Full application");
  await waitForApproval(page);

  // the timeline reached the decision and the tab title says a decision waits
  await expect(page.getByRole("heading", { name: "Senior AI Engineer", level: 1 })).toBeVisible();
  await expect(page).toHaveTitle(/^● /);

  // the match lists each requirement with its status in words
  const match = page.getByRole("region", { name: /How your profile fits/ });
  await expect(match.getByText("LangGraph", { exact: true })).toBeVisible();
  await expect(match.getByText(/transferable/i).first()).toBeVisible();

  const message = page.getByLabel("Message to the recruiter");
  await message.fill("My own words: I build RAG and MCP systems in Python.");
  await page.getByRole("button", { name: /Approve with my edits/ }).click();

  await expect(page.getByText("Saved to your applications.")).toBeVisible();
  await expect(page).not.toHaveTitle(/^● /);
  await page.getByRole("link", { name: /Open the tracker/ }).first().click();

  await expect(page).toHaveURL(/\/tracker\/$/);
  const row = page.getByRole("row", { name: /Senior AI Engineer/ }).first();
  await expect(row).toBeVisible();
  await expect(row.getByText("Acme")).toBeVisible();

  // move it along: the change is announced and survives a reload
  await row.getByLabel(/^Status of/).selectOption("sent");
  await expect(page.getByText(/marked as sent\./)).toBeAttached();
  await page.reload();
  await expect(page.getByRole("row", { name: /Senior AI Engineer/ }).first().getByLabel(/^Status of/)).toHaveValue(
    "sent",
  );
});

test("a quick check stops for a decision, then writes the application", async ({ page }) => {
  await startRun(page, "Quick check");

  const write = page.getByRole("button", { name: "Write the application" });
  await expect(write).toBeVisible();
  await expect(page.getByRole("button", { name: "Skip this offer" })).toBeVisible();
  await write.click();

  await waitForApproval(page);
  await expect(page.getByRole("button", { name: /Approve/ })).toBeEnabled();
});
