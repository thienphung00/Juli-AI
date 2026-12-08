"use client";

import { DASH, dayMonth, fmt } from "../../lib/shopee-analytics/format";
import { useResource } from "../../lib/shopee-analytics/use-resource";
import { useReco } from "../../lib/shopee-decisions/context";
import type { PlanApi, PlanResponse, PlanStockProduct, PlanStockSku } from "../../lib/shopee-decisions/plan-types";

/**
 * Kế hoạch › "Tồn kho" (batch 2, owner 2026-12-07): per product of the draft plan, Tồn hiện tại · Bán/ngày ·
 * Hết hàng khoảng · Cần nhập thêm, counting the plan's cards (`GET plan/stock`). A product with more than one
 * SKU lists its SKUs under it. An unknown reads "—", never 0.
 */

type Line = Pick<PlanStockProduct, "stock" | "per_day" | "runs_out_on" | "need">;

const cells = (l: Line) => [l.stock === null ? DASH : fmt(l.stock), l.per_day === null ? DASH : fmt(l.per_day, 1), l.runs_out_on ? dayMonth(l.runs_out_on) : DASH, l.need === null ? DASH : fmt(l.need)] as const;

function Row({ label, line, sub, testId }: { readonly label: string; readonly line: Line; readonly sub?: boolean; readonly testId: string }) {
  const [stock, perDay, out, need] = cells(line);
  return (
    <div className={`kh-stock__row${sub ? " kh-stock__row--sku" : ""}`} data-testid={testId} role="row">
      <span>{label}</span>
      <span>{stock}</span>
      <span>{perDay}</span>
      <span>{out}</span>
      <b data-testid={`${testId}-need`}>{need}</b>
    </div>
  );
}

const skuLabel = (s: PlanStockSku): string => [s.variation_name, s.sku_code].filter(Boolean).join(" · ") || s.model_id || DASH;

/** The key changes when the plan's cards, versions or groups change, so the block reloads with them. */
export function stockKey(plan: PlanResponse): string {
  const cards = plan.cards.map((c) => `${c.card_id}:${c.chosen_version}:${JSON.stringify(c.what_if ?? {})}`).join(",");
  return `${cards}|${(plan.groups ?? []).map((g) => g.id).join(",")}`;
}

export function PlanStockBox({ api, plan }: { readonly api: PlanApi; readonly plan: PlanResponse }) {
  const host = useReco();
  const load = api.stock;
  const res = useResource(() => (load ? load() : Promise.resolve(null)), `${host.shopKey}|plan-stock|${stockKey(plan)}`);
  if (!load || plan.cards.length === 0 || res.status !== "ready" || !res.data || res.data.products.length === 0) return null;
  return (
    <div className="kh-stock" data-testid="kh-stock">
      <h3>Tồn kho</h3>
      <div aria-label="Tồn kho" className="kh-stock__table" role="table">
        <div className="kh-stock__row kh-stock__row--head" role="row">
          <span>Sản phẩm</span>
          <span>Tồn hiện tại</span>
          <span>Bán/ngày</span>
          <span>Hết hàng khoảng</span>
          <span>Cần nhập thêm</span>
        </div>
        {res.data.products.map((p) => (
          <div key={p.product_id} role="rowgroup">
            <Row label={p.name} line={p} testId={`kh-stock-${p.product_id}`} />
            {p.skus.length > 1 ? p.skus.map((s) => <Row key={s.key} label={skuLabel(s)} line={s} sub testId={`kh-stock-sku-${s.key}`} />) : null}
          </div>
        ))}
      </div>
    </div>
  );
}
