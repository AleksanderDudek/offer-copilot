import AxeBuilder from "@axe-core/playwright";
import type { Page } from "@playwright/test";
import { expect, test } from "./fixtures";
import { OFFER } from "./helpers";

// specs/011 AC9: an automated axe check of the main pages finds no serious or critical violations.

const WCAG = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

async function expectNoSeriousViolations(page: Page): Promise<void> {
  const { violations } = await new AxeBuilder({ page }).withTags(WCAG).analyze();
  const serious = violations
    .filter((v) => v.impact === "serious" || v.impact === "critical")
    .map((v) => `${v.id} (${v.impact}): ${v.nodes.map((n) => n.target.join(" ")).join(", ")}`);
  expect(serious).toEqual([]);
}

const PAGES = [
  { path: "/", heading: /./, ready: "Start the application" },
  { path: "/history/", heading: "Every run" },
  { path: "/tracker/", heading: "Your applications" },
  { path: "/me/", heading: "What the copilot knows about you" },
  { path: "/dashboard/", heading: "How the copilot is doing" },
];

for (const p of PAGES) {
  test(`axe: ${p.path}`, async ({ page }) => {
    await page.goto(p.path);
    await expect(page.getByRole("heading", { level: 1, name: p.heading })).toBeVisible();
    if (p.ready) await expect(page.getByRole("button", { name: p.ready })).toBeVisible();
    await page.waitForLoadState("networkidle");
    await expectNoSeriousViolations(page);
  });
}

test("axe: a run waiting for approval", async ({ page, request }) => {
  const res = await request.post("/runs", { data: { input: OFFER } });
  expect(res.status()).toBe(202);
  const { run_id } = (await res.json()) as { run_id: string };
  await page.goto(`/run/?id=${run_id}`);
  await expect(page.getByText("Your turn.")).toBeVisible();
  await expect(page.getByLabel("Message to the recruiter")).toBeEditable();
  await expectNoSeriousViolations(page);
});
