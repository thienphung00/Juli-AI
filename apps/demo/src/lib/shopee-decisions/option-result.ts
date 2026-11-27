// P98 / ADR-122 d.5: the wire shape of one option result — mirrors
// backend/src/juli_backend/services/shopee_builder/engine/contract.py WIRE_KEYS exactly.
// Money and counts are numbers (VND / count); pct are percent numbers (3.5 = +3,5 %); null = unknown.

import type { ForecastBlock } from "./forecast-display";

export type Driver = "views" | "ctr" | "ctor" | "aov";

type NowAfter = { readonly now: number | null; readonly after: number | null };
/** Owner #124 Q8: Shopee's all-credited GMV / orders / ROAS of an ads result. */
export interface ShopeeFigures {
  readonly gmv: NowAfter;
  readonly orders: NowAfter;
  readonly roas: NowAfter;
}

/** Owner #124 Q8: "4,0 (Shopee: 5,8)" when Shopee's shown figure differs from ours; else ours alone. */
export function withShopee(ours: string, shopee: string | null | undefined): string {
  return shopee === null || shopee === undefined || shopee === ours ? ours : `${ours} (Shopee: ${shopee})`;
}

/** Shopee's figure of an ads block (null when the result predates it or Shopee did not say). */
export function shopeeOf(a: { readonly shopee?: ShopeeFigures }, metric: keyof ShopeeFigures, when: keyof NowAfter): number | null {
  return a.shopee?.[metric]?.[when] ?? null;
}
/** Forecast grill F2: the shop's data stops at `through` (no numbers then). */
export interface DataStale {
  readonly dataset: "orders" | "traffic";
  readonly through: string;
}

/** Forecast grill F2: "Đơn hàng đến 12/11" / "Lượt truy cập đến 09/11"; null without a marker. */
export function staleText(stale: DataStale | null | undefined): string | null {
  if (!stale) return null;
  const m = /^\d{4}-(\d{2})-(\d{2})/.exec(stale.through);
  if (!m) return null;
  return `${stale.dataset === "orders" ? "Đơn hàng" : "Lượt truy cập"} đến ${m[2]}/${m[1]}`;
}

/** UI grill G4: the ΔGMV ÷ chi phí line's name, from the server (registry metric `card_return`). */
export const roiLabel = (r: Pick<OptionResult, "roi"> | null | undefined): string => r?.roi?.label || CARD_RETURN_LABEL;
export const CARD_RETURN_LABEL = "ΔGMV / chi phí";

export type Basis = "measured" | "product_history" | "shop" | "pooled" | "prior" | "not_estimable";

export interface DeltaMoney {
  readonly value: number | null;
  readonly pct: number | null;
}

export interface DeltaProfit extends DeltaMoney {
  readonly low: number | null;
  readonly high: number | null;
  /** Track P: "contribution" = Δ Lợi nhuận đóng góp (before ads and affiliate). */
  readonly basis?: string;
}

export interface FunnelColumn {
  readonly views: number | null;
  readonly ctr: number | null;
  readonly ctor: number | null;
  readonly orders: number;
  readonly aov: number | null;
  readonly gmv: number;
  readonly profit: number | null;
  readonly by_source: Readonly<Record<string, Readonly<Record<string, number | null>>>>;
}

/** P100 B.15: an edit of a running Dịch vụ hiển thị campaign — the campaign's own CPA facts (`*.now` today, `*.after` with the edit; null = chưa ước tính được). */
export interface AdsEditFacts {
  readonly lever: "budget" | "roas" | "add_product" | "remove_product" | string;
  readonly campaign: string;
  readonly days: number;
  readonly spend_basis: string;
  readonly spend_text: string;
  readonly spend: { readonly now: number | null; readonly after: number | null };
  readonly orders: { readonly now: number | null; readonly after: number | null };
  readonly cpa: { readonly now: number | null; readonly after: number | null };
  readonly break_even_cpa: number | null;
  readonly verdict: { readonly now: "co_lai" | "lo" | null; readonly after: "co_lai" | "lo" | null };
  readonly verdict_text: { readonly now: string | null; readonly after: string | null };
  readonly profit_after_ads: { readonly now: number | null; readonly after: number | null };
  /** Owner #121: the campaign's OWN products' ROAS (direct GMV ÷ spend). */
  readonly roas_shopee: { readonly now: number | null; readonly after: number | null };
  /** Owner #124 Q8: Shopee's all-credited figures beside ours; absent on results stored before. */
  readonly shopee?: ShopeeFigures;
  readonly incremental: { readonly share: number | null; readonly orders_all: number | null; readonly orders_extra: number | null };
  readonly cancel_rate_pct: number | null;
}

export interface OptionResult {
  readonly kind: string;
  readonly label: string;
  readonly days: number;
  readonly horizon: "duration" | "first_30_days";
  readonly drivers: readonly Driver[];
  readonly estimable: boolean;
  /** Forecast grill F2: the shop's data stops at `through`; not estimable then, no numbers. */
  readonly stale?: DataStale | null;
  /** Forecast grill F3: metrics whose change is inside the noise band (their delta is null, shown "—"). */
  readonly within_noise?: readonly ("gmv" | "orders" | "profit")[];
  /** F2 (forecast/2): the one forecast; absent on a result stored before it. */
  readonly forecast?: ForecastBlock | null;
  readonly basis: Basis;
  readonly basis_weak: boolean;
  readonly delta: {
    readonly profit: DeltaProfit | null;
    readonly gmv: DeltaMoney;
    readonly orders: DeltaMoney & { readonly note: string | null };
  };
  readonly build_up: readonly { readonly key: string; readonly amount: number; readonly text: string }[];
  readonly drivers_pct: readonly { readonly metric: Driver; readonly label: string; readonly pct: number | null }[];
  readonly cost: {
    readonly total: number;
    readonly break_even_orders: number | null;
    readonly break_even_aov: number | null;
    readonly text: string;
    /** UI grill G8: a flash sale's money given to buyers ("Tiền giảm cho khách ~X đ"). */
    readonly discount_given?: { readonly amount: number | null; readonly text: string } | null;
    /** #78 / #87: the offers the total is made of (total = Σ offers.total + fixed). Optional for results stored before them. */
    readonly offers?: readonly { readonly label: string; readonly expected_uses: number; readonly per_use: number; readonly total: number; readonly max_discount?: { readonly cap: number; readonly binding_orders: number; readonly qualifying_orders: number } | null; readonly takeup?: { readonly rate: number; readonly basis: 'measured' | 'prior' } | null }[];
    readonly fixed?: number;
  };
  readonly after: {
    readonly days: number;
    readonly label: string;
    readonly gmv_before: number;
    readonly gmv_after: number | null;
    readonly profit_before: number | null;
    readonly profit_after: number | null;
  };
  /** P99b: the same Δ rescaled to 30 days. P100 B.6: no longer shown anywhere in the UI; the server still sorts by it (the comparison order), so the field stays on the wire. */
  readonly per_30d: { readonly profit: number | null; readonly gmv: number | null; readonly orders: number | null; readonly secondary?: boolean; readonly label?: string };
  /** P100-C (B.4): ROI = ΔGMV ÷ chi phí (incremental); value/text null without a cost or an estimate. Optional for results stored before P100-C. */
  readonly roi?: { readonly value: number | null; readonly text: string | null; readonly metric_id?: string; readonly label?: string };
  /** UI grill G5: why the result has no estimate (null when estimable); the text is the "—" hover, the code is never shown. */
  readonly reason_code?: string | null;
  readonly reason_text?: string | null;
  /** P100-C (B.6): profit ÷ GMV before / after (percent numbers) and the shift in points. */
  readonly margin?: { readonly metric_id?: string; readonly before_pct: number | null; readonly after_pct: number | null; readonly shift_pts: number | null };
  readonly detail: {
    readonly before: FunnelColumn;
    readonly low: FunnelColumn | null;
    readonly likely: FunnelColumn | null;
    readonly high: FunnelColumn | null;
  };
  readonly notes: readonly string[];
  /** P100 B.15: Ads edits only (null / absent for every other kind and for results stored before). */
  readonly ads?: AdsEditFacts | null;
}
