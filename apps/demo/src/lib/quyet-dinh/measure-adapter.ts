import type { WorkflowRunListItem } from "@juli/contracts";

import type { MeasureState } from "../shopee-decisions/measure-lifecycle";
import type { MeasureVerdict, MeasurementCard } from "../shopee-decisions/measure-types";
import type { CardView } from "./card-model";
import type { CardLifecycle } from "./lifecycle";
import { listingQualityView, type ListingQualityView } from "./listing-quality";
import { measureHead, resultRows } from "./measure-model";
import type { Measurement } from "./p10-types";
import { addDays } from "./timeline";

/**
 * D153: the TikTok Đo lường tab renders the Shopee rows. This maps a TikTok run + card + lifecycle +
 * measurement into the Shopee `MeasurementCard`; the TikTok-only lines (metrics Shopee lacks, listing
 * quality) ride along as `extraLines`. Nothing is counted or estimated here.
 */

const STATES = new Set<string>(["approved", "scheduled", "executing", "failed", "executed", "live", "measuring", "measured", "overdue", "closed"]);
/** The metric keys the shared row can chip; any other TikTok row key becomes an extra line. */
const SHARED_METRICS = new Set<string>(["views", "ctr", "ctor", "aov", "orders", "gmv", "margin"]);

export interface TiktokMeasureSource {
  readonly run: Pick<WorkflowRunListItem, "id" | "product_name" | "completed_at" | "listing_quality">;
  readonly card: CardView | null;
  readonly measurement: Measurement | null;
  readonly lifecycle: CardLifecycle | null;
}

export interface TiktokClosedSource {
  readonly lifecycle: CardLifecycle;
  readonly title: string;
}

export interface TiktokMeasureEntry {
  readonly card: MeasurementCard;
  /** The run behind the row (null for a closed card whose run is not listed). */
  readonly runId: string | null;
  readonly extraLines: readonly string[];
  /** Sandbox listing edit: TikTok's own listing diagnosis, Ngày 0 → now. */
  readonly quality: ListingQualityView | null;
}

function verdictOf(m: Measurement | null): MeasureVerdict {
  const d14 = m?.stage === "final" ? m.verdict?.day14 : null;
  if (d14 === "met") return "trong_khoang";
  if (d14 === "not_met") return "duoi_khoang";
  if (m?.stage === "final") return "chua_ket_luan";
  return "dang_do";
}

function dateOnly(iso: string | null | undefined): string | null {
  return iso ? iso.slice(0, 10) : null;
}

function stateOf(lifecycle: CardLifecycle | null): MeasureState | null {
  return lifecycle && STATES.has(lifecycle.state) ? (lifecycle.state as MeasureState) : null;
}

function baseCard(over: Partial<MeasurementCard> & Pick<MeasurementCard, "card_id" | "title">): MeasurementCard {
  return {
    code: null,
    family: "" as MeasurementCard["family"],
    family_label: "",
    change_kind: "",
    product_id: null,
    started: null,
    ends: null,
    days: 14,
    days_measured: null,
    done: false,
    verdict: "dang_do",
    impact_pct: null,
    lift: { p10: null, p50: null, p90: null },
    metrics: [],
    partial: false,
    label: null,
    data_days_measured: null,
    ...over,
  };
}

function lifecycleFields(lifecycle: CardLifecycle | null): Partial<MeasurementCard> {
  const state = stateOf(lifecycle);
  if (!lifecycle || !state) return {};
  return {
    state,
    state_label: lifecycle.state_label,
    state_since: lifecycle.state_since,
    closed_at: lifecycle.closed_at,
    closed_reason: lifecycle.closed_reason,
    can_replan: lifecycle.can_replan,
  };
}

function entryOf(src: TiktokMeasureSource, sandbox: boolean): TiktokMeasureEntry {
  const { run, card, measurement: m, lifecycle } = src;
  const metrics: { metric: string; change_pct: number | null }[] = [];
  const extraLines: string[] = [];
  if (m) {
    const shown = resultRows(m);
    m.rows.forEach((row, i) => {
      if (SHARED_METRICS.has(row.key)) {
        metrics.push({ metric: row.key, change_pct: row.before && row.actual !== null ? row.actual / row.before - 1 : null });
      } else {
        const v = shown[i];
        extraLines.push(`${v.name} · ${v.before} → ${v.actual} · ${v.verdict}`);
      }
    });
  }
  const quality = sandbox ? listingQualityView(run.listing_quality) : null;
  const state = stateOf(lifecycle);
  const started = lifecycle?.planned_start ?? dateOnly(run.completed_at);
  const done = m?.stage === "final" || state === "measured" || state === "closed";
  return {
    card: baseCard({
      card_id: lifecycle?.action_card_id ?? card?.id ?? run.id,
      title: card?.title ?? run.product_name,
      family_label: card?.meta.split(" · ")[0] ?? "",
      started,
      ends: lifecycle?.planned_end ?? dateOnly(run.completed_at ? addDays(run.completed_at, 14) : null),
      done,
      verdict: verdictOf(m),
      actual: m?.stage === "final" ? { final: true, metrics: {}, verdict: { label: measureHead(m).chip.label } } : null,
      metrics,
      ...lifecycleFields(lifecycle),
    }),
    runId: run.id,
    extraLines,
    quality,
  };
}

/** One row per card: open or closed, never both (a retried card has several runs). */
export function buildTiktokMeasureEntries(sources: readonly TiktokMeasureSource[], closed: readonly TiktokClosedSource[], sandbox: boolean): TiktokMeasureEntry[] {
  const byCard = new Map<string, TiktokMeasureEntry>();
  for (const src of sources) {
    const entry = entryOf(src, sandbox);
    const seen = byCard.get(entry.card.card_id);
    if (!seen || (!seen.card.metrics.length && entry.card.metrics.length)) byCard.set(entry.card.card_id, entry);
  }
  for (const { lifecycle, title } of closed) {
    if (byCard.has(lifecycle.action_card_id)) continue;
    byCard.set(lifecycle.action_card_id, {
      card: baseCard({ card_id: lifecycle.action_card_id, title, started: lifecycle.planned_start, ends: lifecycle.planned_end, done: true, ...lifecycleFields(lifecycle) }),
      runId: lifecycle.run_ids[0] ?? null,
      extraLines: [],
      quality: null,
    });
  }
  return [...byCard.values()];
}
