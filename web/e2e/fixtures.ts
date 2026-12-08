import { expect, test as base } from "@playwright/test";

// Every page runs under the Content-Security-Policy the API sends with it (app/api/web.py). Something the policy
// blocks is a broken page, so a CSP report or an uncaught error in the console fails the test that caused it.
export const test = base.extend<{ cleanConsole: void }>({
  cleanConsole: [
    async ({ page }, use) => {
      const problems: string[] = [];
      page.on("console", (m) => {
        if (m.type() === "error" && /Content Security Policy/i.test(m.text())) problems.push(m.text());
      });
      page.on("pageerror", (e) => problems.push(`uncaught: ${e.message}`));
      await use();
      expect(problems, problems.join("\n")).toEqual([]);
    },
    { auto: true },
  ],
});

export { expect };
