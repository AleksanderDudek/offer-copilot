import { expect, test } from "./fixtures";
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

  // specs/013 AC6: beside the draft, a note says a model wrote it, which models, and who the author is
  const note = page.getByRole("note", { name: "About this draft" });
  await expect(note).toContainText("Drafted by a model");
  await expect(note).toContainText("Models in this run:");
  await expect(note).toContainText("fake:primary");
  await expect(note).toContainText("check every line before you send it");

  const edited = "My own words: I build RAG and MCP systems in Python.";
  await page.getByLabel("Message to the recruiter").fill(edited);
  await page.getByRole("button", { name: /Approve with my edits/ }).click();

  await expect(page.getByText("Saved to your applications.")).toBeVisible();
  // what was saved is the edited message, not the draft the model wrote
  const runId = new URL(page.url()).searchParams.get("id");
  const saved = await page.request.get("/applications");
  expect(saved.ok()).toBe(true);
  const entry = ((await saved.json()) as { run_id: string; recruiter_message: string }[]).find(
    (a) => a.run_id === runId,
  );
  expect(entry?.recruiter_message).toBe(edited);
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
