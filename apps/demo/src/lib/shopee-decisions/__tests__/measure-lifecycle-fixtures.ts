/**
 * SWAPPABLE: synthetic Đo lường lifecycle rows, built against the field list of session A's t1
 * (state key, state_label, state_since VN date, closed_at ISO Z, closed_reason, can_replan; data_days_measured is a REQUEST, not in t1). When A's
 * real fixture lands, replace the body of `lifecycleCards` and keep the export names.
 */
import type { MeasurementCard, MeasurementStates } from "../types";

export const base = (over: Partial<MeasurementCard>): MeasurementCard => ({
  card_id: "m1", code: "JC-2612-0001", title: "Voucher giảm 5 %", family: "voucher", family_label: "Ưu đãi · Voucher", change_kind: "min_spend_voucher", product_id: "P1",
  started: "2026-11-01", ends: "2026-11-30", days: 30, days_measured: 30, done: false, verdict: "dang_do", impact_pct: null,
  lift: { p10: 0.05, p50: 0.1, p90: 0.15 }, actual: null, metrics: [], partial: false, label: null, ...over,
});

const actual = {
  metrics: { gmv: { thuc_te: 9_000_000, hien_tai: 8_000_000, delta: 1_000_000, delta_pct: 12.5, days_measured: 30, days: 30 } },
  days_measured: 30, days: 30, label: "Đã đo 30/30 ngày", final: true, verdict: { key: "k", label: "Trong khoảng" },
};

export const lifecycleCards = (): MeasurementCard[] => [
  base({ card_id: "dang", state: "measuring", state_label: "Đang đo", state_since: "2026-12-01", days_measured: 9, data_days_measured: 7 }),
  base({ card_id: "xong", state: "measured", state_label: "Đã đo", state_since: "2026-12-05", done: true, verdict: "trong_khoang", actual, data_days_measured: 28 }),
  base({ card_id: "qh1", state: "overdue", state_label: "Quá hạn", state_since: "2026-12-02", started: null, ends: null, days_measured: null, data_days_measured: null, can_replan: true }),
  base({ card_id: "qh0", state: "overdue", state_label: "Quá hạn", state_since: "2026-12-02", started: null, ends: null, days_measured: null, data_days_measured: null, can_replan: false }),
  base({ card_id: "kkl", state: "closed", state_label: "Đã đóng", state_since: "2026-12-08", closed_at: "2026-12-08T03:00:00Z", closed_reason: "khong_ket_luan", data_days_measured: 12 }),
  base({ card_id: "dong", state: "closed", state_label: "Đã đóng", state_since: "2026-12-09", closed_at: "2026-12-09T03:00:00Z", closed_reason: "finished", done: true, verdict: "trong_khoang", actual, data_days_measured: 30 }),
];

export const lifecycleStates = (): MeasurementStates => ({ platform: "shopee", cards: lifecycleCards() });
