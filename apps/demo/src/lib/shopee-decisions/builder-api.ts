import type { BannerSpec, Prefill } from "./banner";
import type { OptionResult } from "./option-result";
import { ShopeeApiError } from "../shopee-analytics/client";
import { refreshAuthSession } from "../auth-refresh";
import { readAuthSession } from "../supabase-auth";
import type { PlanResponse } from "./plan-types";

/**
 * P92 client of the builder API (`fasttrack/contracts/p92-api.md`): the product picker, variations,
 * the version evaluator / comparer / chooser, keyword table and LLM drafts, and the exclusions rule.
 * Same paths for the seller (`/v1/demo/shopee`) and Juli Ops (`/v1/ops/shops/{id}/shopee`).
 */

export const DEMO_BUILDER_BASE = "/v1/demo/shopee" as const;

export function opsBuilderBase(shopId: string): string {
  return `/v1/ops/shops/${encodeURIComponent(shopId)}/shopee`;
}

/** The P92 builder is on; `NEXT_PUBLIC_P92_BUILDER=0` falls back to the P91 builder (kill switch). */
export function p92BuilderEnabled(): boolean {
  return process.env.NEXT_PUBLIC_P92_BUILDER !== "0";
}

type N = number | null;

// ── B-1 picker, exclusions ───────────────────────────────────────────────

export type ProductSort = "gmv_90d" | "orders_90d" | "orders_30d" | "name";

export interface PickerProduct {
  readonly item_id: string;
  readonly name: string;
  /** A URL or Seller Centre's bare image id (shown through `shopeeImageSrc`). */
  readonly image_url?: string | null;
  readonly status?: string | null;
  readonly orders_30d: number;
  readonly orders_90d: number;
  readonly gmv_30d: N;
  readonly gmv_90d: N;
  readonly gmv_basis?: string | null;
  readonly price: N;
  readonly stock: N;
  readonly variation_count: number;
  readonly has_cost: boolean;
  readonly variations_with_cost?: number;
  readonly missing_cost_chip: string | null;
  readonly excluded: boolean;
  readonly exclude_reason: string | null;
  /** P97 D85.12: the table picker's filter columns (absent on an older server = unknown). */
  readonly category?: string | null;
  readonly category_path?: string | null;
  readonly margin_pct?: N;
  readonly ctor_30d?: N;
  readonly ctor_prev_30d?: N;
  readonly ctor_down?: boolean | null;
  readonly has_proposal?: boolean;
  readonly in_ads?: boolean;
  readonly in_kol?: boolean;
  /** E20 / E50: what Seller Centre shows now (read by the Connector); absent or null = not read yet. */
  readonly current_first_line?: string | null;
  readonly current_commission_pct?: number | null;
}

export interface PickerResult {
  readonly platform?: string;
  readonly window: { readonly from: string; readonly to: string; readonly days: number };
  readonly sort: ProductSort;
  readonly count: number;
  readonly offset: number;
  readonly limit: number;
  readonly excluded_hidden: number;
  readonly missing_cost_count: number;
  readonly products: readonly PickerProduct[];
}

export interface PickerQuery {
  readonly q?: string;
  readonly sort?: ProductSort;
  readonly limit?: number;
  readonly offset?: number;
  readonly includeExcluded?: boolean;
}

export interface ExclusionReason {
  readonly key: string;
  readonly label: string;
}

export interface ExclusionRow {
  readonly item_id: string;
  readonly name: string;
  readonly reason: string;
  readonly reason_label: string;
  readonly set_by?: string | null;
  readonly set_at?: string | null;
  readonly note?: string | null;
  /** Optional figures the server may add. */
  readonly gmv_30d?: N;
  readonly gmv_90d?: N;
}

export interface ExclusionList {
  readonly excluded: readonly ExclusionRow[];
  readonly count: number;
  readonly reasons: readonly ExclusionReason[];
}

// ── B-2 variations ───────────────────────────────────────────────────────

export interface VariationRow {
  readonly variation_id: string;
  readonly name: string;
  readonly sku?: string | null;
  readonly list_price: N;
  readonly selling_price: N;
  /** What the buyer pays today, a running shop programme / flash price included. */
  readonly paid_price?: N;
  /** The smallest whole % off the list price that goes below `paid_price` (null = unknown). */
  readonly min_discount_pct?: number | null;
  readonly pack_count: N;
  readonly pack_source?: "set" | "name" | "single" | string | null;
  readonly pack_source_label?: string | null;
  readonly price_per_unit: N;
  readonly price_per_measure?: N;
  readonly measure_label?: string | null;
  readonly margin_pct: N;
  readonly profit_per_unit: N;
  readonly margin_label: string | null;
  readonly margin_reason: string | null;
  readonly has_cost: boolean;
  readonly stock: N;
  /** Orders of the variation in the last 30 days, when the server sends it (P96). */
  readonly orders_30d?: N;
}

export interface VariationList {
  readonly item_id: string;
  readonly name: string;
  readonly excluded: boolean;
  readonly exclude_reason: string | null;
  readonly columns: readonly string[];
  readonly margin_basis: string;
  readonly vat?: { readonly label?: string | null } | null;
  readonly missing_cost: readonly string[];
  readonly variations: readonly VariationRow[];
}

export interface CoPurchase {
  readonly anchor: { readonly item_id: string; readonly name: string };
  readonly orders_with_anchor: number;
  readonly orders_total: number;
  readonly suggestions: readonly {
    readonly item_id: string;
    readonly name: string;
    readonly together: number;
    readonly orders_with_partner: number;
    readonly share_of_anchor_orders: N;
    readonly share_of_partner_orders: N;
  }[];
}

export interface AdsCampaigns {
  readonly daily_cap: N;
  readonly cap_rule?: string | null;
  readonly campaigns: readonly {
    readonly campaign_key: string;
    readonly name: string;
    readonly campaign_id?: string | null;
    readonly type_label?: string | null;
    readonly status_label?: string | null;
    readonly running?: boolean | null;
    readonly daily_budget: N;
    readonly roas_target: N;
    readonly spend_per_day: N;
    readonly roas_direct: N;
    readonly break_even_roas: N;
    readonly products: readonly {
      readonly item_id: string;
      readonly name: string;
      readonly spend: N;
      readonly roas_direct: N;
      readonly break_even_roas: N;
      readonly below_break_even: boolean;
      readonly excluded?: boolean;
    }[];
  }[];
}

// ── B-4 versions ─────────────────────────────────────────────────────────

/** One version in a request: `kind` plus the kind's own fields (see the table in p92-api.md §3). */
export interface BuilderVersion {
  readonly kind: string;
  readonly label?: string;
  readonly [field: string]: unknown;
}

export interface Band {
  readonly low: N;
  readonly p50: N;
  readonly high: N;
  /** Only on the profit band when p50 is null for an unpriced cost: `profit_cost_missing` and its sentence. */
  readonly reason_code?: string | null;
  readonly reason_text?: string | null;
}

export interface DriverMetric {
  readonly key: string;
  readonly label: string;
  readonly unit: "vnd" | "pct" | "count" | "ratio" | string;
  readonly before: N;
  readonly after_p50: N;
}

export interface BuilderWarning {
  readonly type: string;
  readonly message?: string;
  /** `cost_unknown` / `profit_unknown`: the code (e.g. `profit_cost_missing`) and its sentence. */
  readonly reason_code?: string | null;
  readonly reason_text?: string | null;
  readonly sku?: string;
  readonly kind?: string;
  readonly floor?: N;
  readonly min_unit_price?: N;
  readonly [extra: string]: unknown;
}

/** P97 D85.9: one of the seven before -> after rows of So sánh. `after` is P10 / P50 / P90. */
export interface BeforeAfterRow {
  readonly key: "gmv" | "margin" | "orders" | "aov" | "ctor" | "ctr" | "views";
  readonly label: string;
  readonly unit: "vnd" | "pct" | "count";
  readonly before: number | null;
  readonly after: { readonly low: number | null; readonly p50: number | null; readonly high: number | null } | null;
  /** The lever has no modelled effect on this metric: `reason` says why; the range is the before. */
  readonly unchanged: boolean;
  readonly reason: string | null;
}

export interface BeforeAfter {
  readonly scope: "shop" | "product";
  readonly rows: readonly BeforeAfterRow[];
  readonly range: string;
  readonly note: string;
}

/** P97 D85.13: one row of a many-target card: its own figures (monthly, P50 + range) and floor breaches. */
export interface OutcomeTarget {
  readonly id: string;
  readonly kind: "item" | "campaign" | string;
  readonly name?: string | null;
  readonly ok: boolean;
  readonly refusal?: { readonly code?: string; readonly message?: string } | null;
  readonly dgmv_p50?: N;
  readonly dorders_p50?: N;
  readonly dprofit_p50?: N;
  readonly dprofit_p10?: N;
  readonly dprofit_p90?: N;
  readonly cost_month?: N;
  readonly floor_ok?: boolean;
  readonly breach?: boolean;
  readonly breaches?: readonly BuilderWarning[];
}

/** P99b: the dates the builder set for a version; its result covers exactly these days. */
export interface VersionDates {
  readonly from: string | null;
  readonly to: string | null;
  readonly days: N;
  readonly set: boolean;
  /** "01/12 – 10/12 (10 ngày)" or "30 ngày đầu"; null = no dates and no days. */
  readonly label: string | null;
}

export interface BuilderOutcome {
  readonly index: number;
  readonly dates?: VersionDates | null;
  readonly kind: string;
  readonly label: string;
  readonly ok: boolean;
  /** P98 d.5: the option result (`OptionResult.json()`); when present the card is drawn from it alone. */
  readonly result?: OptionResult;
  /** P99: this version's own "hôm nay" (same shape as the evaluation's). */
  readonly today?: BuilderToday;
  readonly refusal?: { readonly code?: string; readonly message?: string } | string | null;
  readonly title?: string;
  readonly card_kind?: string;
  readonly change_kind?: string;
  /** P97 D85.9: GMV, biên, đơn, AOV, CTOR, CTR, lượt xem: before -> after with the range. */
  readonly before_after?: BeforeAfter;
  readonly driver?: {
    readonly metrics: readonly DriverMetric[];
    readonly target_metric?: string | null;
    readonly relative_lift?: Readonly<Record<string, N>> | null;
  };
  readonly delta?: {
    readonly gmv: Band | null;
    readonly orders: Band | null;
    readonly profit: Band | null;
    readonly certain_profit?: N;
    readonly orders_note?: string | null;
    /** The figures above cover `days` days (the change's own, up to 30). */
    readonly per?: string;
    readonly days?: number;
    readonly per_day?: { readonly gmv: Band | null; readonly orders: Band | null; readonly profit: Band | null; readonly cost: N } | null;
    readonly period?: { readonly days: number; readonly gmv: Band | null; readonly orders: Band | null; readonly profit: Band | null; readonly cost: N } | null;
    readonly per_order?: { readonly basis: "order" | "voucher_use"; readonly orders: number; readonly cost: N; readonly profit: Band | null } | null;
  };
  readonly voucher?: import("./types").VoucherDetail | null;
  /** Inputs that differ from P1 without changing the result, named (compare only). */
  readonly same_as_first_notes?: readonly string[];
  readonly margin_before_pct?: N;
  readonly margin_after_pct?: N;
  readonly profit_status?: "ok" | "chua_tinh" | string;
  readonly cost_known?: boolean;
  readonly cost?: {
    readonly amount: N;
    /** P99c: always the version's own days. */
    readonly period_days?: N;
    /** P99c: where the figure comes from; `reason` / `reason_text` say why it is null. */
    readonly source?: "money_layer" | "result" | null;
    readonly reason?: string | null;
    readonly reason_text?: string | null;
    readonly per_unit?: N;
    readonly label?: string | null;
    readonly low?: N;
    readonly high?: N;
    readonly expected_units?: N;
    readonly sample?: { readonly qty: number; readonly unit_cost: N; readonly ship_fee: N; readonly total: N } | null;
  } | null;
  /** P96d: the orders this version's "hôm nay" figures stand on (shop, or its products). */
  readonly base?: { readonly scope: "shop" | "product" | string; readonly items: readonly string[]; readonly aov: N; readonly margin_pct: N } | null;
  readonly break_even?: {
    readonly applies: boolean;
    /** P96: "aov" for a basket-size lever (voucher) — it pays back through the AOV of the orders that use it. */
    readonly basis?: "aov" | string;
    readonly aov_now?: N;
    readonly aov_needed?: N;
    readonly extra_orders: N;
    /** P99c: the version's own days; `source` "none" = no figure (reason e.g. `no_result_for_days`). */
    readonly source?: "money_layer" | "result" | "none" | null;
    readonly period_days?: N;
    readonly ctor_now?: N;
    readonly ctor_needed?: N;
    readonly reason?: string | null;
    readonly ctor_reason?: string | null;
    /** Vietnamese texts of the two reasons, when the server sends them (P96). */
    readonly reason_text?: string | null;
    readonly ctor_reason_text?: string | null;
  } | null;
  readonly basis?: { readonly key: "product_history" | "shop" | "prior" | "insufficient" | string; readonly label: string; readonly detail?: string | null } | null;
  readonly warnings?: readonly BuilderWarning[];
  readonly breach?: boolean;
  readonly details?: Readonly<Record<string, unknown>>;
  /** P97 D85.13: the targets of a many-target card: `sum` = each target is its own change, `joint` = one voucher over a list. */
  readonly targets?: readonly OutcomeTarget[];
  readonly targets_mode?: "sum" | "joint" | string;
  readonly targets_note?: string | null;
  /** How the Connector will fill the card in: one bulk pass where Shopee has a bulk edit, else one job per target. */
  readonly fill?: { readonly mode: "bulk" | "per_target" | string; readonly targets: number } | null;
}

export interface TableRowBand {
  readonly key: string;
  readonly label?: string;
  readonly unit: "vnd" | "band" | "pct" | "driver" | string;
  readonly values: readonly unknown[];
}

/** P99: "hôm nay" on the scope its versions stand on (`shop`, or the versions' own `product` funnel). */
export interface BuilderToday {
  readonly as_of?: string;
  readonly scope?: "shop" | "product" | string;
  readonly items?: readonly string[];
  readonly mixed_scopes?: boolean;
  readonly gmv_30d: N;
  readonly orders_30d: N;
  readonly aov: N;
  /** Owner #87: the shop's AOV and the evaluated products' AOV (null without one), whatever the scope. */
  readonly shop_aov?: N;
  readonly product_aov?: N;
  readonly margin_pct: N;
  readonly profit_30d?: N;
  readonly views_30d?: N;
  readonly clicks_30d?: N;
  readonly ctr?: N;
  readonly ctor?: N;
  readonly window?: { readonly from: string; readonly to: string; readonly days: number };
  readonly spend_per_day?: N;
  readonly spend_cap?: N;
}

export interface BuilderEvaluation {
  readonly saved: false;
  readonly best_profit_p50: number | null;
  readonly today: BuilderToday;
  readonly table: { readonly rows: readonly TableRowBand[] };
  readonly versions: readonly BuilderOutcome[];
  /** P99c: version indexes in So sánh's order (Δ lợi nhuận per day of the set dates, unknown last). */
  readonly compare?: readonly number[];
  readonly sort_basis?: SortBasis;
}

export interface SortBasis {
  readonly key: string;
  readonly label: string;
  readonly detail?: string | null;
}

export interface BuilderBreach {
  readonly type: string;
  readonly sku?: string;
  readonly floor?: N;
  readonly min_unit_price?: N;
  readonly [extra: string]: unknown;
}

export interface ChooseResult {
  readonly id: string;
  readonly code?: string | null;
  readonly status: string;
  readonly origin?: string;
  readonly position?: number;
  readonly primary?: boolean;
  readonly product_queue?: number | null;
  readonly versions?: readonly { readonly index?: number; readonly chosen?: boolean; readonly label?: string; readonly status?: string }[];
  readonly outcome?: BuilderOutcome;
}

export interface KeywordRow {
  readonly keyword: string;
  readonly sources: readonly string[];
  readonly volume: N;
  readonly difficulty: N;
  readonly cpc_min?: N;
  readonly cpc_max?: N;
  readonly volume_status?: string | null;
  readonly in_title: boolean;
  readonly role?: string | null;
  readonly competitor_titles?: number;
  readonly ads?: { readonly spend: N; readonly clicks: N; readonly orders: N; readonly gmv: N; readonly roas: N } | null;
}

export interface KeywordTable {
  readonly item_id: string;
  readonly title: string;
  readonly title_chars: number;
  readonly max_title_chars: number;
  readonly sources: readonly { readonly key: string; readonly label: string; readonly present: boolean; readonly count: number; readonly reason: string | null }[];
  readonly keywords: readonly KeywordRow[];
}

export interface TitleDraft {
  readonly title: string;
  readonly chars: number;
  readonly keywords?: { readonly covered: readonly string[]; readonly missing: readonly string[] };
  readonly note?: string | null;
  /** Sample shop only: "seeded" (pre-written) or "llm" (the live AI draft), shown side by side. */
  readonly source?: "seeded" | "llm";
}

export interface TitleDrafts {
  readonly item_id: string;
  readonly current_title?: string;
  readonly max_chars: number;
  readonly drafts: readonly TitleDraft[];
  readonly dropped?: readonly { readonly text: string; readonly reason: string }[];
  readonly warnings?: readonly unknown[];
  /** P100 S2-D, sample shop only: "seeded" (pre-written) or "llm" (the live draft). */
  readonly source?: "seeded" | "llm" | "seller";
  /** P100 S2-D, sample shop only: live AI drafts left for this product. */
  readonly live_left?: number;
}

export interface CoverOverlay {
  readonly layout: "banner_top" | "banner_bottom" | "corner_tag" | string;
  readonly price_vnd?: number | null;
  readonly original_price_vnd?: number | null;
  readonly discount_pct?: number | null;
  readonly voucher_text?: string | null;
  readonly pack_text?: string | null;
  readonly badge_text?: string | null;
  readonly hook_text?: string | null;
}

export interface CoverDrafts {
  readonly concepts: readonly { readonly overlay: CoverOverlay; readonly variation_id?: string | null; readonly hook_text?: string | null; readonly rationale?: string | null }[];
  readonly dropped?: readonly unknown[];
  readonly layouts?: readonly string[];
  readonly note?: string | null;
}

export interface DescriptionDrafts {
  readonly drafts: readonly { readonly first_line: string; readonly chars: number; readonly note?: string | null }[];
  readonly dropped?: readonly unknown[];
  readonly max_chars: number;
}

/** "Chạy cùng nhau": the cards saved from the ticked versions and the plan with its groups. */
export interface GroupResult extends PlanResponse {
  readonly saved: readonly { readonly id: string; readonly code: string | null; readonly indexes: readonly number[] }[];
  readonly placed: readonly { readonly card_id: string; readonly code: string | null; readonly version: number; readonly group: string; readonly moved: boolean }[];
}

/** One product of the step-1 cards (`GET …/channel-split/products`, built by the Tổng quan backend; any field may be null). */
export type WeakestMetric = "views" | "ctr" | "ctor" | "aov" | "orders";
export interface ChannelSplitProduct {
  readonly product_id: string;
  readonly name?: string | null;
  readonly image_url?: string | null;
  readonly gmv?: N;
  readonly margin?: N;
  readonly organic_gmv?: N;
  readonly ads_gmv?: N;
  readonly affiliate_gmv?: N;
  readonly weakest_metric?: WeakestMetric | null;
}
export interface ChannelSplitProducts {
  readonly from?: string;
  readonly to?: string;
  readonly products: readonly ChannelSplitProduct[];
}

/** P100 S2-E: what the Ảnh bìa banner editor opens with (`GET /builder/products/{id}/banner`). */
export interface BannerContext {
  readonly item: { readonly item_id: string; readonly name: string; readonly cover_url: string | null; readonly price: number | null };
  /** The colours a banner may take: the shop's style profile, else the default palette. */
  readonly palette: readonly string[];
  /** The card's banner (latest wins), or null. */
  readonly stored: { readonly spec: BannerSpec; readonly source: string; readonly created_at: string | null } | null;
  /** Values Juli read from a card or the listing, per banner kind, with their sources. */
  readonly prefill: Readonly<Record<string, Prefill>>;
}

export interface BannerSaved {
  readonly id: string;
  readonly spec: BannerSpec;
  readonly source: string;
}

// ── T6: the cost editor (Cài đặt › Thông số shop) ───────────────────────

/** Where a stored unit cost comes from: its own variation, the whole product, or none (assumed 1/3). */
export type CostSource = "variation" | "product" | null;

export interface CostEditorRow {
  /** `""` = the product has no variations. */
  readonly variation_id: string;
  readonly name: string | null;
  readonly sku: string | null;
  readonly list_price: N;
  readonly pack_count: number;
  readonly pack_source: string;
  readonly has_cost: boolean;
  readonly cost_source: CostSource;
  /** The cost of ONE unit as the seller entered it. */
  readonly unit_cost: N;
  /** Unit cost x pack factor, what one sold unit costs. */
  readonly total: N;
  readonly set_by: string | null;
  readonly set_by_user_id: string | null;
  readonly set_at: string | null;
}

export interface CostEditorData {
  readonly name: string;
  readonly item_id: string;
  readonly product_cost: N;
  readonly product_cost_actor: { readonly set_by: string | null; readonly set_by_user_id: string | null; readonly set_at: string | null };
  readonly variations: readonly CostEditorRow[];
}

export interface CostPreviewRow {
  readonly variation_id: string;
  readonly pack_count: number;
  readonly pack_source: string;
  readonly bom: boolean;
  readonly total: N;
  /** False where another cost still wins for that variation. */
  readonly applies: boolean;
  readonly list_price: N;
}

export interface CostPreviewResult {
  readonly previews: readonly CostPreviewRow[];
}

export interface CostSavedRow {
  readonly rule_key: string;
  readonly scope_ref: string;
  readonly unit_cost: number;
  readonly set_by: string | null;
  readonly set_by_user_id: string | null;
  readonly set_at: string | null;
}

/** One save: a `sku_cost` row per selected variation, or one `product_cost` row. */
export interface CostSaved extends CostPreviewResult {
  readonly saved: readonly CostSavedRow[];
}

export interface BuilderApi {
  /** P100 S2-E: the banner editor (seller base only; absent on Ops). */
  banner?(itemId: string, cardId?: string | null): Promise<BannerContext>;
  saveBanner?(body: { readonly itemId: string; readonly cardId?: string | null; readonly spec: BannerSpec }): Promise<BannerSaved>;
  /** Optional: an older client or a mock without it leaves the cards with "—". */
  channelSplitProducts?(period?: string): Promise<ChannelSplitProducts>;
  products(q?: PickerQuery): Promise<PickerResult>;
  variations(itemId: string): Promise<VariationList>;
  coPurchase(itemId: string): Promise<CoPurchase>;
  adsCampaigns(): Promise<AdsCampaigns>;
  keywords(itemId: string): Promise<KeywordTable>;
  evaluate(versions: readonly BuilderVersion[]): Promise<BuilderEvaluation>;
  compare(versions: readonly BuilderVersion[]): Promise<BuilderEvaluation>;
  choose(body: { readonly versions: readonly BuilderVersion[]; readonly chosen: number; readonly primary?: boolean; readonly acknowledgeBreaches?: boolean }): Promise<ChooseResult>;
  /** P97 D85.14: the ticked versions run together as one group (Nhóm) of the plan. */
  group(body: { readonly versions: readonly BuilderVersion[]; readonly members: readonly number[]; readonly days: number; readonly start?: string | null; readonly acknowledgeBreaches?: boolean }): Promise<GroupResult>;
  draftTitle(body: { readonly itemId: string; readonly keywords: readonly string[]; readonly count?: number; readonly regenerate?: boolean }): Promise<TitleDrafts>;
  draftCover(body: { readonly itemId: string; readonly count?: number }): Promise<CoverDrafts>;
  draftDescription(body: { readonly itemId: string; readonly count?: number }): Promise<DescriptionDrafts>;
  /** T6 (seller base only): the picker-driven cost row. `variationIds` null = the whole product; at most 200 ids. */
  costRows?(itemId: string): Promise<CostEditorData>;
  costPreview?(itemId: string, variationIds: readonly string[] | null, unitCost: number): Promise<CostPreviewResult>;
  saveCost?(itemId: string, variationIds: readonly string[] | null, unitCost: number): Promise<CostSaved>;
  clearCost?(itemId: string, variationIds: readonly string[] | null): Promise<void>;
  /** D488: the TOTAL of one variation's pack; the server divides it by that row's pack. */
  saveCostTotal?(itemId: string, variationId: string, total: number): Promise<CostSaved>;
  /** D488: the seller states the pack of a pack-unknown variation (the `pack_count` rule). */
  savePack?(itemId: string, variationId: string, packCount: number): Promise<unknown>;
  exclusions(): Promise<ExclusionList>;
  exclude(itemId: string, reason: string, note?: string | null): Promise<ExclusionRow>;
  undoExclusion(itemId: string, note?: string | null): Promise<void>;
}

/** The Vietnamese name of a version field, for a server validation error (`loc[-1]`). */
export const FIELD_LABELS: Readonly<Record<string, string>> = {
  value: "Giá trị",
  min_spend: "Giá trị đơn hàng tối thiểu",
  max_value: "Mức giảm tối đa",
  usage_limit: "Tổng lượt sử dụng tối đa",
  per_buyer_limit: "Lượt sử dụng tối đa/Người mua",
  start: "Bắt đầu",
  end: "Kết thúc",
  qty: "Số lượng",
  pct: "% giảm",
  price: "Giá",
  limit_per_order: "Giới hạn sản phẩm mua kèm",
  unit_cost: "Chi phí mỗi quà",
  packaging: "Đóng gói mỗi quà",
  amount: "Giá trị đơn hàng tối thiểu",
  discount_pct: "% giảm",
  final_price: "Giá mới",
  change_pct: "Thay đổi (%)",
  units: "Số lượng (suất)",
  slot_hours: "Số giờ của khung",
  pack_count: "Số lượng trong gói",
  stock: "Tồn",
  bid: "Giá thầu",
  daily_budget: "Ngân sách hàng ngày",
  roas_target: "Mục tiêu ROAS",
  title: "Tiêu đề",
  first_line: "Dòng đầu mô tả",
  commission_pct: "Hoa hồng",
  sample_qty: "Số mẫu gửi",
  sample_ship_fee: "Phí ship mỗi mẫu",
  name: "Tên phân loại",
  sku: "SKU",
  label: "Tên",
};

/** A pydantic `detail` list -> "Thông số chưa hợp lệ: Giá trị, Kết thúc." (never a bare HTTP code). */
function validationMessage(detail: readonly unknown[]): string {
  const names: string[] = [];
  for (const d of detail) {
    const loc = typeof d === "object" && d !== null && Array.isArray((d as { loc?: unknown }).loc) ? (d as { loc: unknown[] }).loc : [];
    const last = [...loc].reverse().find((x) => typeof x === "string" && x !== "body" && x !== "versions");
    const name = typeof last === "string" ? FIELD_LABELS[last] : undefined;
    if (name && !names.includes(name)) names.push(name);
  }
  return names.length > 0 ? `Thông số chưa hợp lệ: ${names.join(", ")}.` : "Thông số chưa hợp lệ. Kiểm tra lại các ô vừa nhập.";
}

export const fallbackErrorText = (status: number): string => `Không tính được phương án này (lỗi ${status}). Thử lại hoặc đổi thông số.`;

/** `denial`: `X-Juli-Reviewer-Denied`; a used-up AI draft says so only there (its `detail` is a sentence). */
function errorOf(status: number, payload: unknown, denial: string | null = null): ShopeeApiError {
  let code = denial?.endsWith("_llm_quota") ? denial : "";
  let message = fallbackErrorText(status);
  if (typeof payload === "object" && payload !== null && "detail" in payload) {
    const detail = (payload as { detail: unknown }).detail;
    if (typeof detail === "string") message = detail;
    else if (Array.isArray(detail)) return new ShopeeApiError(status, "invalid_input", validationMessage(detail));
    else if (typeof detail === "object" && detail !== null) {
      const d = detail as { code?: unknown; message?: unknown };
      if (typeof d.code === "string") code = d.code;
      if (typeof d.message === "string") message = d.message;
      return new ShopeeApiError(status, code, message, detail as Readonly<Record<string, unknown>>);
    }
  }
  return new ShopeeApiError(status, code, message);
}

export interface BuilderClientOptions {
  /** `DEMO_BUILDER_BASE` or `opsBuilderBase(shopId)`. */
  readonly base: string;
  readonly token: string;
  /** Seller scope only: the acting shop (`X-Shop-Id`). */
  readonly shopId?: string;
  readonly fetchImpl?: typeof fetch;
}

export function createBuilderApi(options: BuilderClientOptions): BuilderApi {
  const { base, shopId, fetchImpl } = options;
  // The token the last request was accepted with: a refreshed one replaces the one captured at
  // construction, so a long-lived client (the Tự tạo panel) never keeps sending a stale bearer.
  let token = options.token;
  const seller = !base.includes("/ops/");
  /** After a 401: the stored session's token when it differs from `sent`, else a refreshed one. */
  async function newerToken(sent: string): Promise<string | null> {
    const stored = readAuthSession();
    if (stored && stored.accessToken !== sent) return stored.accessToken;
    const next = await refreshAuthSession();
    return next && next.accessToken !== sent ? next.accessToken : null;
  }
  async function call<T>(method: "GET" | "POST" | "PUT" | "DELETE", path: string, body?: unknown, params?: URLSearchParams): Promise<T> {
    const qs = params?.toString();
    const send = (bearer: string) =>
      (fetchImpl ?? fetch)(`${base}${path}${qs ? `?${qs}` : ""}`, {
        method,
        headers: {
          Accept: "application/json",
          Authorization: `Bearer ${bearer}`,
          ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
          ...(shopId ? { "X-Shop-Id": shopId } : {}),
        },
        ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
        cache: "no-store",
      });
    let response = await send(token);
    if (response.status === 401 && seller) {
      const fresh = await newerToken(token);
      if (fresh) {
        response = await send(fresh);
        if (response.status !== 401) token = fresh;
      }
    }
    let payload: unknown = null;
    if (response.status !== 204) {
      try {
        payload = await response.json();
      } catch {
        payload = null;
      }
    }
    if (!response.ok) throw errorOf(response.status, payload, response.headers?.get("X-Juli-Reviewer-Denied") ?? null);
    return payload as T;
  }
  const item = (id: string) => encodeURIComponent(id);
  // Seller: /channel-split/products; Ops: /analytics/channel-split/products.
  const splitPath = base.includes("/ops/") ? "/analytics/channel-split/products" : "/channel-split/products";
  return {
    ...(seller
      ? {
          banner: (id: string, cardId?: string | null) => call<BannerContext>("GET", `/builder/products/${item(id)}/banner`, undefined, cardId ? new URLSearchParams({ card_id: cardId }) : undefined),
          costRows: (id: string) => call<CostEditorData>("GET", `/builder/products/${item(id)}/cost`),
          costPreview: (id: string, variationIds: readonly string[] | null, unitCost: number) =>
            call<CostPreviewResult>("POST", `/builder/products/${item(id)}/cost/preview`, { variation_ids: variationIds, unit_cost: unitCost }),
          saveCost: (id: string, variationIds: readonly string[] | null, unitCost: number) =>
            call<CostSaved>("PUT", `/builder/products/${item(id)}/cost`, { variation_ids: variationIds, unit_cost: unitCost }),
          saveCostTotal: (id: string, variationId: string, total: number) =>
            call<CostSaved>("PUT", `/builder/products/${item(id)}/cost`, { total, total_variation_id: variationId }),
          savePack: (id: string, variationId: string, packCount: number) =>
            call<unknown>("PUT", `/builder/products/${item(id)}/cost`, { pack_variation_id: variationId, pack_count: packCount }),
          clearCost: async (id: string, variationIds: readonly string[] | null) => {
            const params = new URLSearchParams();
            for (const v of variationIds ?? []) params.append("variation_ids", v);
            await call<unknown>("DELETE", `/builder/products/${item(id)}/cost`, undefined, variationIds ? params : undefined);
          },
          saveBanner: (b: { readonly itemId: string; readonly cardId?: string | null; readonly spec: BannerSpec }) =>
            call<BannerSaved>("POST", "/builder/banner", { item_id: b.itemId, ...(b.cardId ? { card_id: b.cardId } : {}), spec: b.spec }),
        }
      : {}),
    channelSplitProducts: (period = "30d") => call<ChannelSplitProducts>("GET", splitPath, undefined, new URLSearchParams({ period })),
    products: (q = {}) => {
      const p = new URLSearchParams();
      if (q.q) p.set("q", q.q);
      if (q.sort) p.set("sort", q.sort);
      if (q.limit) p.set("limit", String(q.limit));
      if (q.offset) p.set("offset", String(q.offset));
      if (q.includeExcluded) p.set("include_excluded", "true");
      return call<PickerResult>("GET", "/builder/products", undefined, p);
    },
    variations: (id) => call<VariationList>("GET", `/builder/products/${item(id)}/variations`),
    coPurchase: (id) => call<CoPurchase>("GET", `/builder/products/${item(id)}/co-purchase`),
    adsCampaigns: () => call<AdsCampaigns>("GET", "/builder/ads/campaigns"),
    keywords: (id) => call<KeywordTable>("GET", `/builder/products/${item(id)}/keywords`),
    evaluate: (versions) => call<BuilderEvaluation>("POST", "/builder/evaluate", { versions }),
    compare: (versions) => call<BuilderEvaluation>("POST", "/builder/compare", { versions }),
    choose: (b) =>
      call<ChooseResult>("POST", "/builder/choose", {
        versions: b.versions,
        chosen: b.chosen,
        primary: b.primary ?? false,
        acknowledge_breaches: b.acknowledgeBreaches ?? false,
      }),
    group: (b) =>
      call<GroupResult>("POST", "/builder/group", {
        versions: b.versions,
        members: b.members,
        days: b.days,
        ...(b.start ? { start: b.start } : {}),
        acknowledge_breaches: b.acknowledgeBreaches ?? false,
      }),
    draftTitle: (b) =>
      call<TitleDrafts>("POST", "/builder/drafts/title", { item_id: b.itemId, keywords: b.keywords, count: b.count ?? 3, ...(b.regenerate ? { regenerate: true } : {}) }),
    draftCover: (b) => call<CoverDrafts>("POST", "/builder/drafts/cover", { item_id: b.itemId, count: b.count ?? 3 }),
    draftDescription: (b) => call<DescriptionDrafts>("POST", "/builder/drafts/description", { item_id: b.itemId, count: b.count ?? 3 }),
    exclusions: () => call<ExclusionList>("GET", "/exclusions"),
    exclude: (id, reason, note) => call<ExclusionRow>("PUT", `/exclusions/${item(id)}`, { reason, ...(note ? { note } : {}) }),
    undoExclusion: async (id, note) => {
      await call<unknown>("DELETE", `/exclusions/${item(id)}`, undefined, note ? new URLSearchParams({ note }) : undefined);
    },
  };
}
