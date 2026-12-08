import { expect, type Page } from "@playwright/test";

// The fake models answer every offer with the same "Senior AI Engineer at Acme" analysis and draft
// (tests/graph_fakes.py): the tests follow the flow, not the content.
export const OFFER =
  "Senior AI Engineer at Acme. Requirements: Python, LangGraph, Rust. Nice to have: PostgreSQL. " +
  "B2B, remote, salary 25-30k PLN. We offer interesting work. ".repeat(6);

export async function startRun(page: Page, mode: "Quick check" | "Full application"): Promise<void> {
  await page.goto("/");
  await page.getByLabel("Offer URL or the offer's text").fill(OFFER);
  await page.getByRole("radio", { name: new RegExp(`^${mode}`) }).check();
  const start = mode === "Quick check" ? "Start the quick check" : "Start the application";
  await page.getByRole("button", { name: start }).click();
  await expect(page).toHaveURL(/\/run\/\?id=[0-9a-f]+/);
}

/** The approval step is reached: the banner asks for a decision and the editor holds the stored draft. */
export async function waitForApproval(page: Page): Promise<void> {
  await expect(page.getByText("Your turn.")).toBeVisible();
  await expect(page.getByLabel("Message to the recruiter")).toBeEditable();
}
