import { describe, expect, it } from "vitest";
import {
  DASH,
  formatDongText,
  formatFractionPercent,
  formatNumber,
  formatPercentPoints,
  formatRoas,
  parseNumberInput,
} from "../number-format";

describe("number-format (owner #126/#127)", () => {
  it("groups thousands with commas and uses a period for decimals", () => {
    expect(formatNumber(1188134)).toBe("1,188,134");
    expect(formatNumber(1234567.891, 2)).toBe("1,234,567.89");
    expect(formatNumber(999)).toBe("999");
    expect(formatNumber(0)).toBe("0");
  });
  it("writes money with a spaced đ suffix and a real minus", () => {
    expect(formatDongText(1188134)).toBe("1,188,134 đ");
    expect(formatDongText(-77488)).toBe("−77,488 đ");
    expect(formatDongText(-0.4)).toBe("0 đ");
  });
  it("writes percents with a period decimal and a spaced % sign", () => {
    expect(formatPercentPoints(10.94)).toBe("10.9 %");
    expect(formatFractionPercent(0.0366, 2)).toBe("3.66 %");
    expect(formatPercentPoints(-3)).toBe("−3.0 %");
  });
  it("gives ROAS two decimals", () => {
    expect(formatRoas(3.99)).toBe("3.99");
    expect(formatRoas(4)).toBe("4.00");
  });
  it("prints a dash for a missing value, never 0", () => {
    expect(formatNumber(null)).toBe(DASH);
    expect(formatNumber(undefined)).toBe(DASH);
    expect(formatNumber(Number.NaN)).toBe(DASH);
    expect(formatDongText(null)).toBe(DASH);
    expect(formatPercentPoints(undefined)).toBe(DASH);
    expect(formatRoas(null)).toBe(DASH);
  });
});

describe("parseNumberInput", () => {
  it("reads the new format", () => {
    expect(parseNumberInput("1,000,000", { integerOnly: true })).toBe(1000000);
    expect(parseNumberInput("1,000", { integerOnly: true })).toBe(1000);
    expect(parseNumberInput("10.9")).toBe(10.9);
    expect(parseNumberInput("1,234.5")).toBe(1234.5);
    expect(parseNumberInput("1,188,134 đ", { integerOnly: true })).toBe(1188134);
  });
  it("still reads the old format", () => {
    expect(parseNumberInput("1.000.000", { integerOnly: true })).toBe(1000000);
    expect(parseNumberInput("1.000", { integerOnly: true })).toBe(1000);
    expect(parseNumberInput("10,9")).toBe(10.9);
    expect(parseNumberInput("1.234,5")).toBe(1234.5);
  });
  it("reads plain digits and rejects text", () => {
    expect(parseNumberInput("120000", { integerOnly: true })).toBe(120000);
    expect(parseNumberInput("")).toBeNull();
    expect(parseNumberInput("abc")).toBeNull();
    expect(parseNumberInput("1,2,x")).toBeNull();
    expect(parseNumberInput("−5")).toBe(-5);
  });
});

describe("the seller's typed numbers reach the screens' parsers in both formats", () => {
  it("builder-p92 num accepts 1,000 / 3.5 and the old 3,5", async () => {
    const { num } = await import("../shopee-decisions/builder-p92");
    expect(num("1,000")).toBe(1000);
    expect(num("3.5")).toBe(3.5);
    expect(num("3,5")).toBe(3.5);
    expect(num("")).toBeNull();
    expect(num("x")).toBeNull();
  });
  it("the whole-number box (p98-shared num) accepts 1,000,000 and the old 1.000.000", async () => {
    const { num } = await import("../../components/shopee-decisions/builder-p92/p98-shared");
    expect(num("1,000,000")).toBe(1000000);
    expect(num("1.000.000")).toBe(1000000);
    expect(num("120000")).toBe(120000);
    expect(num("")).toBeNull();
  });
  it("the banner editor's value parser reads money digits and a percent in either format", async () => {
    const { parseValue } = await import("../shopee-decisions/banner");
    expect(parseValue("money", "1,000,000")).toBe(1000000);
    expect(parseValue("money", "1.000.000")).toBe(1000000);
    expect(parseValue("pct", "10.5")).toBe(10.5);
    expect(parseValue("pct", "10,5")).toBe(10.5);
  });
});
