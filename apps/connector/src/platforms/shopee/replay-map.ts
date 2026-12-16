// 0.3.38 (contract 3.3 / 3.4 / 3.5 / 4): mapping of the old-day replays. One post per dataset and day (never one
// per answer page), whether the day was read whole (`complete`), and the days Shopee cannot answer
// (`unavailable`, contract 7): an all-empty answer for a day older than 30 days is a retention cut-off, never a real zero.

import { L1_SOURCES, mapCapturedAll, type Mapped, type Row } from "./map";
import { classify, itemRowsInAnswer, type ReaderJob, type ReaderResponse, totalOf } from "./reader";
import { gmt7Date, gmt7DateStart } from "../../core/time";

/** Days older than this answer zeros / empty lists from outside Shopee's retention (probe 01/12). */
export const REAL_ZERO_MAX_AGE_DAYS = 30;

/** Whole days from `day` to the GMT+7 day of `nowMs` (>= 0 for a past day). */
export function ageDays(day: string, nowMs: number): number {
  return Math.round((gmt7DateStart(gmt7Date(Math.floor(nowMs / 1000))) - gmt7DateStart(day)) / 86_400);
}

/** The run's answer says posts carry `complete` (contract >= 2), or the job was cut by its budget. */
export const sendsComplete = (job: Pick<ReaderJob, "v2" | "budgetCut">): boolean => job.v2 === true || job.budgetCut === true;

/** No row carries a number other than an id: an answer of zeros. */
export function allZeroRows(rows: readonly Row[]): boolean {
  return rows.every((row) => Object.entries(row).every(([key, value]) => key === "item_id" || typeof value !== "number" || value === 0));
}

/**
 * The flags of one mapped day: `unavailable` (empty or all-zero past 30 days: nothing is posted),
 * `answeredEmpty` (a whole, empty day <= 30 days old: a 0-row post), `complete: false` (cut short).
 */
export function flagDay(mapped: Mapped, whole: boolean, job: Pick<ReaderJob, "v2" | "budgetCut">, nowMs: number): Mapped {
  if (mapped.drift) return mapped;
  const old = ageDays(mapped.date, nowMs) > REAL_ZERO_MAX_AGE_DAYS;
  if (old && whole && (mapped.rows.length === 0 || allZeroRows(mapped.rows))) {
    return { ...mapped, rows: [], unavailable: "empty_past_30" };
  }
  return {
    ...mapped,
    ...(mapped.rows.length === 0 && whole ? { answeredEmpty: true } : {}),
    ...(!whole && sendsComplete(job) ? { complete: false } : {}),
  };
}

function paramOf(url: string, name: string): string | null {
  try {
    return new URL(url, "https://banhang.shopee.vn").searchParams.get(name);
  } catch {
    return null;
  }
}

/** A list (one performance table, or one source) was paged to its end: the last page answered, short or at `total`. */
function listWhole(answers: ReaderResponse[]): boolean {
  const last = [...answers].sort((a, b) => (a.page ?? 1) - (b.page ?? 1)).at(-1);
  if (!last || classify(last.status, last.body) !== "ok") return false;
  const size = Number(paramOf(last.url, "page_size")) || 10;
  const rows = itemRowsInAnswer(last.body);
  const total = totalOf(last.body);
  return rows < size || (total !== undefined && (last.page ?? 1) * size >= total);
}

/**
 * The item_lists reader's answers → one post per dataset and day: item_performance, and item_by_source with
 * the rows of all five sources (each row carries its `source`). A day with no usable answer is not posted.
 */
export function mapItemLists(job: ReaderJob, responses: ReaderResponse[]): Mapped[] {
  const out: Mapped[] = [];
  const days = [...new Set(responses.map((r) => r.day).filter((d): d is string => typeof d === "string"))].sort();
  for (const day of days) {
    for (const dataset of ["item_performance", "item_by_source"] as const) {
      const answers = responses.filter((r) => r.day === day && r.endpoint === dataset);
      const ok = answers.filter((r) => classify(r.status, r.body) === "ok");
      if (ok.length === 0) continue;
      const all = ok.flatMap((r) => mapCapturedAll({ url: r.url, body: r.body, capturedAt: r.capturedAt }));
      // R0.N2: the models[] of an item_performance answer map to sku_performance rows: a post of their own
      const mapped = all.filter((m) => m.dataset === dataset);
      const skuPosts = all.filter((m) => m.dataset === "sku_performance");
      const first = mapped[0];
      if (!first) continue;
      const drifted = mapped.find((m) => m.drift);
      if (drifted) {
        out.push(drifted);
        continue;
      }
      const groups =
        dataset === "item_performance"
          ? [answers]
          : L1_SOURCES.map((source) => answers.filter((r) => paramOf(r.url, "l1_source") === source));
      const whole = groups.every((group) => group.length > 0 && listWhole(group));
      const nowMs = Math.max(...ok.map((r) => r.capturedAt));
      out.push(flagDay({ ...first, rows: mapped.flatMap((m) => m.rows) }, whole, job, nowMs));
      const skuFirst = skuPosts[0];
      if (skuFirst) out.push(flagDay({ ...skuFirst, rows: skuPosts.flatMap((m) => m.rows) }, whole, job, nowMs));
    }
  }
  return out;
}

/**
 * item_traffic posts (one per day): a day whose items were not all read is `complete: false`; a day older than 30 days
 * that answered zeros everywhere is not posted (`unavailable`).
 */
export function flagTrafficDays(job: ReaderJob, posts: Mapped[], responses: ReaderResponse[], wholeDays: readonly string[]): Mapped[] {
  const nowMs = Math.max(0, ...responses.map((r) => r.capturedAt));
  return posts.map((post) => flagDay(post, wholeDays.includes(post.date), job, nowMs));
}
