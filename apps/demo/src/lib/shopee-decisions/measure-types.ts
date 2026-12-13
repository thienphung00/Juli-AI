/**
 * The Đo lường card types, shared by Shopee and TikTok (D153). Types only, no imports of a host or a
 * client, so the signed-out sample can render the shared row without pulling the Shopee API closure.
 */

export type N = number | null;

export type Family = "ads" | "promotion" | "voucher" | "sale" | "combo" | "affiliate" | "listing" | "mega_sale";

export type MeasureVerdict = "dang_do" | "duoi_khoang" | "trong_khoang" | "vuot_khoang" | "chua_ket_luan";

export interface MeasurementCard {
  readonly card_id: string;
  readonly code: string | null;
  readonly title: string;
  readonly family: Family;
  readonly family_label: string;
  readonly change_kind: string;
  readonly product_id: string | null;
  /** null: no confirmed start yet (or reverted) — nothing is measured, every figure is a dash. */
  readonly started: string | null;
  readonly ends: string | null;
  readonly days: number | null;
  readonly days_measured: number | null;
  readonly done: boolean;
  /** "Đã hoàn tác": the row is listed, never measured. Absent while the API leaves such cards out. */
  readonly reverted?: boolean;
  readonly verdict: MeasureVerdict;
  /** A fraction (0.08 = +8 %). */
  readonly impact_pct: number | null;
  readonly lift: { readonly p10: N; readonly p50: N; readonly p90: N };
  /** Still on the wire; never shown (one amount, no range). */
  readonly band?: { readonly p10: N; readonly p50: N; readonly p90: N };
  /** F7.5: the running Thực tế per metric against hiện tại (`actual.metrics`), the label "Đã đo k/N ngày" and the final verdict. */
  readonly actual?: import("./forecast-display").ActualBlock | null;
  readonly group?: unknown;
  readonly clean?: boolean | null;
  /** F7.6: the other cards this one is measured together with ("đo chung"). */
  readonly measured_with?: readonly string[];
  readonly metrics: readonly { readonly metric: string; readonly change_pct: number | null }[];
  readonly partial: boolean;
  /** The start is the recorded "Đã làm" of an ambiguous change: the % and the days are null (dashes). */
  readonly start_unproven?: boolean;
  readonly label: string | null;
  /** B4: an applied ads card's Thực tế vs Dự kiến on its campaign's own days (backend `running.build_ads_actual`); null / absent otherwise. */
  readonly ads_actual?: AdsActualBlock | null;
  /** B9 card lifecycle (session A, Shopee only): absent until the API sends it. */
  readonly state?: import("./measure-lifecycle").MeasureState | null;
  /** The server's Vietnamese word for `state` (lifecycle.STATE_LABELS). */
  readonly state_label?: string | null;
  /** The VN calendar date (YYYY-MM-DD) the card entered `state`. */
  readonly state_since?: string | null;
  /** ISO timestamp with Z. */
  readonly closed_at?: string | null;
  /** "finished" (14-day close) | "khong_ket_luan" (inconclusive). */
  readonly closed_reason?: string | null;
  /** quá hạn: the seller may edit / re-plan the card. */
  readonly can_replan?: boolean;
  /** "Ngày đo": days with ingested data inside the window, counted by the backend (never by the client). */
  readonly data_days_measured?: number | null;
  /** D423: a closed card whose Thực tế was read in full; its stored figures are final and shown as sent. */
  readonly frozen?: boolean;
}

/** `roas` = registry `roas_direct` (b10-a1), sent by the server; absent on blocks stored before it. */
export type AdsActualKey = "spend" | "orders" | "gmv" | "cpa" | "roas" | "profit";

export interface AdsActualMetric {
  readonly thuc_te: N;
  readonly du_kien: N;
  readonly delta: N;
  readonly days_measured: number;
  readonly days: number;
}

export interface AdsActualBlock {
  readonly kind: "ads" | string;
  readonly card_id: string | null;
  readonly campaign_key: string | null;
  readonly metrics: Partial<Record<AdsActualKey, AdsActualMetric>>;
  readonly profit_per_order: N;
  /** "stored" (the card's own) | "current" (a card approved before it was stored): data only, never shown. */
  readonly profit_per_order_basis: string;
  readonly days_measured: number;
  readonly days: number;
  readonly label: string | null;
  readonly final: boolean;
  readonly from: string;
  readonly to: string;
}

export interface MeasurementStates {
  readonly platform: string;
  readonly cards: readonly MeasurementCard[];
}
