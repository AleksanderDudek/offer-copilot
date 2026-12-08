// Offer text and model output reach the page only through <Markdown>: nothing in them may become live HTML.
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { Markdown } from "./Markdown";

const html = (text: string) => renderToStaticMarkup(<Markdown text={text} />);

describe("Markdown", () => {
  it("drops raw HTML, inline and block", () => {
    const out = html(
      'Hi <script>alert(1)</script> <b onclick="x()">bold</b>\n\n<iframe src="https://evil.test"></iframe>',
    );
    expect(out).not.toMatch(/<script|<iframe|<b[ >]|onclick/i);
    expect(out).toContain("Hi");
  });

  it("keeps only http(s) links, opened in a new tab without the opener", () => {
    const out = html("[a](https://example.com) [b](javascript:alert(1)) [c](data:text/html,x) [d](mailto:x@y.z)");
    expect(out).toContain('href="https://example.com"');
    expect(out).toContain('rel="noopener noreferrer nofollow"');
    expect(out).not.toMatch(/javascript:|data:|mailto:/i);
    expect(out.match(/<a /g)).toHaveLength(1);
  });

  it("never loads an image (a tracking pixel would tell the sender the offer was opened)", () => {
    const out = html("![pixel](https://tracker.test/p.gif) text");
    expect(out).not.toMatch(/<img|tracker\.test/);
  });

  it("renders ordinary markdown", () => {
    expect(html("**strong** and `code`")).toBe(
      '<div class="prose"><p><strong>strong</strong> and <code>code</code></p></div>',
    );
  });
});
