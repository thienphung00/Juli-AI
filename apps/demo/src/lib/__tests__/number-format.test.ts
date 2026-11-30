import { describe, expect, it } from "vitest";
import {
  DASH,
  formatUses,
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

describe("no screen formatter glues a unit to a number or uses a hyphen minus", () => {
  it("prints a space before đ and %, a real minus, comma thousands and period decimals", async () => {
    const sa = await import("../shopee-analytics/format");
    const jf = await import("../juli/format");
    const of = await import("../ops/format");
    const vf = await import("../vn-format");
    const pf = await import("../quyet-dinh/p10-format");
    const sf = await import("../shop-inputs/format");
    const oc = await import("../../components/shopee-decisions/option-card/format");
    const p98 = await import("../../components/shopee-decisions/builder-p92/p98-shared");
    const outputs: string[] = [];
    for (const v of [1188134, -77488, 0.5, 12345.678, 10.94, -3]) {
      outputs.push(
        sa.vnd(v), sa.sv(v), sa.pc(v / 100), sa.pp(v), sa.chipOf(100, 100 + v).text, sa.chipPt(10, 10 + v).text,
        sa.chipFromChange(v).text, jf.formatDong(v), jf.formatSignedDong(v), jf.formatPercent(v),
        of.fmtPct(v / 100), of.fmtSignedPct(v), of.fmtM(v * 1000), vf.money(v), vf.signedMoney(v), vf.pct(v / 100),
        vf.change(100, 100 + v).text, pf.ratioText(v / 100), sf.fmtVnd(v), sf.fmtPct(v), oc.signedMoney(v),
        oc.signedPct(v), p98.vnd(v), p98.pct(v),
      );
    }
    for (const out of outputs) {
      expect(out, out).not.toMatch(/\d[%đ]/);
      expect(out, out).not.toMatch(/-\d/);
      expect(out, out).not.toMatch(/\d\.\d{3}\b(?!\.)/);
    }
    expect(sa.vnd(1188134)).toBe("1,188,134 đ");
    expect(sa.pp(10.94)).toBe("10.9 %");
  });
});

describe("formatUses (expected voucher uses: Số liệu panel and version table)", () => {
  it("whole stays whole, otherwise one decimal, never rounded to a whole number", () => {
    expect(formatUses(11)).toBe("11");
    expect(formatUses(1250)).toBe("1,250");
    expect(formatUses(10.9278)).toBe("10.9");
    expect(formatUses(1.2307)).toBe("1.2");
    expect(formatUses(0.4)).toBe("0.4");
    expect(formatUses(10.96)).toBe("11");
    expect(formatUses(0)).toBe("0");
    expect(formatUses(null)).toBe(DASH);
    expect(formatUses(Number.NaN)).toBe(DASH);
  });
});
