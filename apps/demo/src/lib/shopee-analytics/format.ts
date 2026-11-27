/**
 * Number formats of the Shopee shop screens (owner #126/#127): `1,234,567 đ`, `3.66 %`, a real
 * minus (U+2212) and an explicit sign on changes; the digits come from `lib/number-format`. `null`
 * is "not known" and always prints "—", never 0.
 */
import {
  DASH as NUM_DASH,
  MINUS as NUM_MINUS,
  formatDongText,
  formatFractionPercent,
  formatNumber,
  formatPercentPoints,
  isShown,
} from "../number-format";

export const DASH = NUM_DASH;
const MINUS = NUM_MINUS;

function finite(n: number | null | undefined): n is number {
  return isShown(n);
}

/** 1234567.891 → "1,234,568"; with `d` decimals "1,234,567.89". */
export function fmt(n: number | null | undefined, d = 0): string {
  return formatNumber(n, d);
}

/** "1,234,567 đ". */
export function vnd(n: number | null | undefined): string {
  return formatDongText(n);
}

/** "+1,234 đ" / "−1,234 đ". */
export function sv(n: number | null | undefined): string {
  if (!finite(n)) return DASH;
  const r = Math.round(n);
  return `${r >= 0 ? "+" : MINUS}${fmt(Math.abs(r))} đ`;
}

/** A fraction as a percent: 0.0366 → "3.66 %". */
export function pc(x: number | null | undefined, d = 2): string {
  return formatFractionPercent(x, d);
}

/** Percent points as a percent: 18.4 → "18.4 %". */
export function pp(x: number | null | undefined, d = 1): string {
  return formatPercentPoints(x, d);
}

/** Forecast orders, unsigned: whole orders ("12"), "< 1" for anything between 0 and 1, "0" for none. Mirrors the backend's `vn.count`. */
export function vnCount(n: number | null | undefined): string {
  if (!finite(n)) return DASH;
  const v = Math.abs(n);
  if (v < 1e-9) return "0";
  if (v < 1) return "< 1";
  return fmt(Math.floor(v + 0.5), 0);
}

/** Forecast orders with direction: "+12" / "−3"; "< 1" (no sign) under one order; "+0" for none. Append " đơn" at the call site. */
export function signedOrders(n: number | null | undefined): string {
  if (!finite(n)) return DASH;
  const s = vnCount(n);
  if (s === "< 1") return s;
  return `${n < 0 && s !== "0" ? MINUS : "+"}${s}`;
}

export function count(n: number | null | undefined): string {
  return fmt(n, 0);
}

export type Tone = "up" | "down" | "flat";
export interface Chip {
  readonly text: string;
  /** `null` = flat / unknown. */
  readonly up: boolean | null;
  /** The relative change (fraction) or the point change. */
  readonly r: number;
}

/** "▲ 12,3%" for a relative change of `now` against `before`. */
export function chipOf(before: number | null | undefined, now: number | null | undefined): Chip {
  if (!finite(before) || !finite(now) || before === 0) return { text: DASH, up: null, r: 0 };
  const r = now / before - 1;
  if (Math.abs(r) < 0.0005) return { text: "0.0 %", up: null, r };
  return { text: `${r > 0 ? "▲" : "▼"} ${fmt(Math.abs(r) * 100, 1)} %`, up: r > 0, r };
}

/** "▲ 1,2 điểm" for two percent-point figures (margin, discount). */
export function chipPt(before: number | null | undefined, now: number | null | undefined): Chip {
  if (!finite(before) || !finite(now)) return { text: DASH, up: null, r: 0 };
  const d = now - before;
  if (Math.abs(d) < 0.05) return { text: "0.0 điểm", up: null, r: d };
  return { text: `${d > 0 ? "▲" : "▼"} ${fmt(Math.abs(d), 1)} điểm`, up: d > 0, r: d };
}

/** A percent-point change reported by the API (`change_pct`) as a chip. */
export function chipFromChange(changePct: number | null | undefined): Chip {
  if (!finite(changePct)) return { text: DASH, up: null, r: 0 };
  if (Math.abs(changePct) < 0.05) return { text: "0.0 %", up: null, r: 0 };
  return {
    text: `${changePct > 0 ? "▲" : "▼"} ${fmt(Math.abs(changePct), 1)} %`,
    up: changePct > 0,
    r: changePct / 100,
  };
}

export function toneOfChip(chip: Chip, invert = false): Tone {
  if (chip.up === null) return "flat";
  return chip.up !== invert ? "up" : "down";
}

/** "01/11" from "2026-11-01". */
export function dayMonth(iso: string | null | undefined): string {
  if (!iso) return DASH;
  const [, m, d] = iso.slice(0, 10).split("-");
  return m && d ? `${d}/${m}` : DASH;
}

/** "01/11–30/11". */
export function rangeText(w: { from: string; to: string } | null | undefined): string {
  return w ? `${dayMonth(w.from)}–${dayMonth(w.to)}` : DASH;
}
