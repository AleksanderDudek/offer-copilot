import { describe, expect, it } from "vitest";
import { figure, pct, safeHref, usd, when } from "./format";

describe("format", () => {
  it("reads ISO times and the compact stamps of eval files", () => {
    expect(when("2026-12-08T16:41:56Z")).toBe(when("20261208T164156Z"));
    expect(when("20261208T164156Z")).not.toBe("20261208T164156Z");
    expect(when("not a date")).toBe("not a date");
    expect(when(null)).toBe("–");
  });

  it("shows counts as integers and scores with three decimals", () => {
    expect(figure(6)).toBe("6");
    expect(figure(0)).toBe("0");
    expect(figure(0.8994)).toBe("0.899");
  });

  it("formats money and shares, with a dash for nothing", () => {
    expect(usd(0.1234567)).toBe("$0.1235");
    expect(usd(null)).toBe("–");
    expect(pct(0.256)).toBe("26%");
    expect(pct(undefined)).toBe("–");
  });

  it("lets only http(s) links leave the app", () => {
    expect(safeHref("https://example.com/job")).toBe("https://example.com/job");
    expect(safeHref("javascript:alert(1)")).toBeUndefined();
    expect(safeHref("data:text/html,x")).toBeUndefined();
  });
});
