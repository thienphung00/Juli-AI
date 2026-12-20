import { DASH, fmt } from "../shopee-analytics/format";
import { amountText, deltaText, type MetricKey } from "./forecast-display";
import { METRIC_NAME } from "../metrics";
import type { MeasurementCard } from "./measure-types";

/**
 * Đo lường card lifecycle (B9, Shopee only): the states, the "Ngày đo" figure and the payload the
 * "Tối ưu" button sends to the Juli Chat. Every figure is read from the API; nothing is counted here.
 */

/** Backend `lifecycle.STATES` (session A t1). */
export type MeasureState = "approved" | "scheduled" | "executing" | "failed" | "executed" | "live" | "measuring" | "measured" | "overdue" | "closed";

/** Fallback only: the API sends `state_label`; these match `lifecycle.STATE_LABELS` exactly. */
export const STATE_LABEL: Record<MeasureState, string> = {
  approved: "Đã duyệt",
  scheduled: "Đã lên lịch",
  executing: "Đang thực hiện",
  failed: "Thất bại",
  executed: "Đã làm",
  live: "Đang chạy",
  measuring: "Đang đo",
  measured: "Đã đo",
  overdue: "Quá hạn",
  closed: "Đã đóng",
};

/** `lifecycle.LABEL_INCONCLUSIVE` / `CLOSED_INCONCLUSIVE`: a closed card that never reached a verdict. */
export const LABEL_INCONCLUSIVE = "Không kết luận";
export const CLOSED_INCONCLUSIVE = "khong_ket_luan";
/** `lifecycle.LABEL_OVERDUE` / `CLOSED_OVERDUE` (D524 / D526): approved, never executed, closed 14 days after approval. */
export const LABEL_OVERDUE = "Quá hạn";
export const CLOSED_OVERDUE = "overdue";

export const STATE_TONE: Record<MeasureState, "flat" | "up" | "down" | "info"> = {
  approved: "flat",
  scheduled: "flat",
  executing: "flat",
  failed: "down",
  executed: "flat",
  live: "flat",
  measuring: "flat",
  measured: "up",
  overdue: "down",
  closed: "info",
};

export function isClosed(c: MeasurementCard): boolean {
  return c.state === "closed";
}

/** The chip word: an inconclusive close reads "Không kết luận", else the server's `state_label`, else the map. */
export function stateText(c: MeasurementCard): string | null {
  if (!c.state) return null;
  if (c.state === "closed" && c.closed_reason === CLOSED_INCONCLUSIVE) return LABEL_INCONCLUSIVE;
  if (c.state === "closed" && c.closed_reason === CLOSED_OVERDUE) return LABEL_OVERDUE;
  return c.state_label || STATE_LABEL[c.state];
}

/** A finished card (or a closed one) carries the Tối ưu button. */
export function canOptimize(c: MeasurementCard): boolean {
  return c.done || isClosed(c);
}

/** "dd/mm" of a YYYY-MM-DD (or ISO) date, a dash when absent. */
export function dayMonth(iso: string | null | undefined): string {
  const m = iso ? /^(\d{4})-(\d{2})-(\d{2})/.exec(iso) : null;
  return m ? `${m[3]}/${m[2]}` : DASH;
}

/** "Ngày đo": the backend's data-day count; a dash while the field is missing (no calendar fallback). */
export function dataDaysText(c: MeasurementCard): string {
  const n = c.data_days_measured;
  if (typeof n !== "number" || !Number.isFinite(n)) return DASH;
  return c.days ? `${fmt(n, 0)}/${fmt(c.days, 0)}` : fmt(n, 0);
}

export function dataDaysPct(c: MeasurementCard): number {
  const n = c.data_days_measured;
  return typeof n === "number" && c.days ? Math.min(100, Math.round((n / c.days) * 100)) : 0;
}

export interface OptimizeFigure {
  readonly metric: string;
  readonly expected: number | null;
  readonly measured: number | null;
  readonly baseline: number | null;
}

export interface OptimizePayload {
  readonly card_id: string;
  readonly code: string | null;
  readonly kind: string;
  readonly title: string;
  readonly product_id: string | null;
  readonly product_name: string | null;
  /** Dự kiến: the card's expected lift (a fraction) at p50. */
  readonly expected_lift: number | null;
  readonly figures: readonly OptimizeFigure[];
  readonly verdict: string | null;
}

export function buildOptimizePayload(c: MeasurementCard, productName: string | null): OptimizePayload {
  const figures: OptimizeFigure[] = [];
  for (const [key, m] of Object.entries(c.ads_actual?.metrics ?? {})) {
    if (m) figures.push({ metric: key, expected: m.du_kien, measured: m.thuc_te, baseline: null });
  }
  for (const [key, m] of Object.entries(c.actual?.metrics ?? {})) {
    if (m) figures.push({ metric: key, expected: null, measured: m.thuc_te ?? null, baseline: m.hien_tai ?? null });
  }
  return {
    card_id: c.card_id,
    code: c.code,
    kind: c.change_kind,
    title: c.title,
    product_id: c.product_id,
    product_name: productName,
    expected_lift: c.lift.p50,
    figures,
    verdict: c.actual?.final && c.actual.verdict?.label ? c.actual.verdict.label : null,
  };
}

const PCT = (n: number): string => `${n < 0 ? "−" : "+"}${fmt(Math.abs(n) * 100, 1)} %`;

function figureText(f: OptimizeFigure): string {
  const key = f.metric as MetricKey;
  const parts: string[] = [(METRIC_NAME as Record<string, string>)[f.metric] ?? f.metric];
  if (f.expected !== null) parts.push(`dự kiến ${amountText(key, f.expected)}`);
  parts.push(`thực tế ${amountText(key, f.measured)}`);
  if (f.baseline !== null && f.measured !== null) parts.push(`so với hiện tại ${deltaText(key, f.measured - f.baseline)}`);
  return parts.join(" ");
}

/** The line the seller's Chat receives: the card, its expected lift and the measured figures. */
export function optimizeText(p: OptimizePayload): string {
  const head = `Tối ưu thẻ ${p.code ?? p.card_id} · ${p.title}${p.product_name ? ` · ${p.product_name}` : ""} (${p.kind})`;
  const lines = [head];
  if (p.expected_lift !== null) lines.push(`Dự kiến: ${PCT(p.expected_lift)}`);
  if (p.figures.length) lines.push(`Đã đo: ${p.figures.map(figureText).join("; ")}`);
  if (p.verdict) lines.push(`Kết luận: ${p.verdict}`);
  return lines.join("\n");
}
