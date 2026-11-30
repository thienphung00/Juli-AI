/**
 * The one number formatter of the demo screens (owner #126/#127): comma thousands, period
 * decimals ("1,188,134 đ", "10.9 %", a return on ad spend "3.99"), a real minus (U+2212),
 * "—" for a missing value (never 0). Every screen formatter delegates here. Excel exports, emails and the
 * Connector keep their own formats and never import this.
 */

export const DASH = "—";
export const MINUS = "−";

/** Beyond this a figure is a numerical artefact (e.g. a division by ~0), never a shop amount. */
const MAX_SHOWN = 1e12;

export function isShown(n: number | null | undefined): n is number {
  return typeof n === "number" && Number.isFinite(n) && Math.abs(n) < MAX_SHOWN;
}

/** Groups a non-negative integer string by threes with commas. */
export function groupDigits(whole: string): string {
  return whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

/** 1234567.891 -> "1,234,568"; with `d` decimals "1,234,567.89"; "−" when negative and not rounding to zero. */
export function formatNumber(n: number | null | undefined, d = 0): string {
  if (!isShown(n)) return DASH;
  const s = Math.abs(n).toFixed(d);
  const [whole = "0", frac] = s.split(".");
  return (n < 0 && Number(s) !== 0 ? MINUS : "") + groupDigits(whole) + (frac ? `.${frac}` : "");
}

/** 1188134 -> "1,188,134 đ"; −77488 -> "−77,488 đ". */
export function formatDongText(n: number | null | undefined): string {
  return isShown(n) ? `${formatNumber(Math.round(n))} đ` : DASH;
}

/** A value already in percent points: 10.94 -> "10.9 %". */
export function formatPercentPoints(x: number | null | undefined, d = 1): string {
  return isShown(x) ? `${formatNumber(x, d)} %` : DASH;
}

/** A fraction as a percent: 0.1094 -> "10.9 %". */
export function formatFractionPercent(x: number | null | undefined, d = 1): string {
  return isShown(x) ? `${formatNumber(x * 100, d)} %` : DASH;
}

/** Expected voucher uses (Số liệu panel and version table): whole stays whole ("11", "1,250"), else one decimal ("10.9", "0.4"); never rounded to a whole number. */
export function formatUses(n: number | null | undefined): string {
  if (!isShown(n)) return DASH;
  const one = Number(n.toFixed(1));
  return Number.isInteger(one) ? formatNumber(one) : formatNumber(n, 1);
}

/** A return on ad spend always has two decimals: 3.99 -> "3.99". */
export function formatRoas(x: number | null | undefined): string {
  return formatNumber(x, 2);
}

/**
 * A number the seller typed, in the new ("1,000,000", "10.9") or the old ("1.000.000", "10,9") format.
 * Returns null when it is not a number. With both separators the last one is the decimal point;
 * a repeated separator is a thousands group; a lone "," followed by exactly three digits is a
 * thousands group, a lone "." the same only in `integerOnly` fields (prices, budgets), where a
 * decimal could not have been meant; any other lone separator is a decimal point.
 */
export function parseNumberInput(text: string, opts: { readonly integerOnly?: boolean } = {}): number | null {
  const t = text.trim().replace(/[\s₫đ%]| /g, "");
  if (!/^[+\-−]?[\d.,]+$/.test(t)) return null;
  const neg = /^[-−]/.test(t);
  const body = t.replace(/^[+\-−]/, "");
  const commas = (body.match(/,/g) ?? []).length;
  const dots = (body.match(/\./g) ?? []).length;
  let canonical: string;
  if (commas > 0 && dots > 0) {
    const decimalSep = body.lastIndexOf(",") > body.lastIndexOf(".") ? "," : ".";
    const groupSep = decimalSep === "," ? "." : ",";
    canonical = body.split(groupSep).join("").replace(decimalSep, ".");
  } else if (commas > 1 || dots > 1) {
    canonical = body.replace(/[.,]/g, "");
  } else if (commas === 1 || dots === 1) {
    const sep = commas === 1 ? "," : ".";
    const [head = "", tail = ""] = body.split(sep);
    const threeGroup = tail.length === 3 && head.length >= 1 && head.length <= 3 && head !== "0";
    // "1,000" is always a thousands group; the old "1.000" is one only where a decimal cannot be meant
    const isGroup = threeGroup && (sep === "," || opts.integerOnly === true);
    canonical = isGroup ? head + tail : `${head}.${tail}`;
  } else {
    canonical = body;
  }
  const n = Number(canonical);
  if (!Number.isFinite(n) || canonical === "" || canonical === ".") return null;
  return neg ? -n : n;
}
