/**
 * Batch 9 (D418): a TikTok card's plan and lifecycle state as the backend stored them
 * (`GET /v1/demo/decisions/lifecycle`). Pure helpers only: no fetch here, so the sample
 * door can import it. Dates are shown dd/mm/yyyy; "today" is the Vietnamese day (UTC+7).
 */

/** Q114 / D420 F1: a seller change on TikTok to a field the card would change, before its start. */
export interface OutsideChange {
  readonly field: string;
  readonly value: string | null;
  /** TikTok's update time (ISO, UTC) */
  readonly at: string | null;
  /** Juli's planned value; null while nothing was drafted */
  readonly planned: string | null;
}

export interface CardLifecycle {
  readonly action_card_id: string;
  readonly run_ids: readonly string[];
  readonly planned_start: string | null;
  readonly planned_end: string | null;
  readonly write_method: string | null;
  readonly state: string;
  readonly state_label: string;
  readonly state_since: string | null;
  readonly closed_at: string | null;
  readonly closed_reason: string | null;
  readonly can_replan: boolean;
  /** UTC moment the change reached TikTok (first landed write, 'Đã làm', or promotion start). */
  readonly executed_at?: string | null;
  readonly outside_changes?: readonly OutsideChange[];
}

const VN_OFFSET_MS = 7 * 60 * 60 * 1000;
const ISO_DAY = /^(\d{4})-(\d{2})-(\d{2})/;
const DD_MM_YYYY = /^(\d{2})\/(\d{2})\/(\d{4})$/;

/** "2026-12-05" (or a timestamp starting with it) → "05/12/2026"; empty for none. */
export function formatDdMmYyyy(iso: string | null | undefined): string {
  const match = iso ? ISO_DAY.exec(iso) : null;
  return match ? `${match[3]}/${match[2]}/${match[1]}` : "";
}

/** A UTC timestamp → "dd/mm" of its Vietnamese day; empty for none. */
export function formatDdMm(isoUtc: string | null | undefined): string {
  if (!isoUtc) return "";
  const ms = Date.parse(/[zZ]|[+-]\d{2}:?\d{2}$/.test(isoUtc) ? isoUtc : `${isoUtc}Z`);
  if (Number.isNaN(ms)) return "";
  const day = vnTodayIso(ms);
  return `${day.slice(8, 10)}/${day.slice(5, 7)}`;
}

export const OUTSIDE_FIELD_TEXT: Readonly<Record<string, string>> = {
  title: "Tiêu đề",
  description: "Mô tả",
  main_images: "Ảnh bìa",
  price: "Giá",
};

/** "05/12/2026" → "2026-12-05"; null unless it is a real calendar day. */
export function parseDdMmYyyy(text: string): string | null {
  const match = DD_MM_YYYY.exec(text.trim());
  if (!match) return null;
  const [, dd, mm, yyyy] = match;
  const day = new Date(Date.UTC(Number(yyyy), Number(mm) - 1, Number(dd)));
  if (day.getUTCFullYear() !== Number(yyyy) || day.getUTCMonth() !== Number(mm) - 1 || day.getUTCDate() !== Number(dd)) {
    return null;
  }
  return `${yyyy}-${mm}-${dd}`;
}

/** The Vietnamese calendar day of `nowMs`, as "yyyy-mm-dd". */
export function vnTodayIso(nowMs: number): string {
  return new Date(nowMs + VN_OFFSET_MS).toISOString().slice(0, 10);
}

/** "Sửa kế hoạch" is offered only on an overdue card the backend lets the seller replan. */
export function showReplan(lifecycle: CardLifecycle): boolean {
  return lifecycle.state === "overdue" && lifecycle.can_replan;
}

export function closedCards(items: readonly CardLifecycle[]): CardLifecycle[] {
  return items.filter((item) => item.state === "closed");
}

/** Each run id → its card's lifecycle (a retried card has several runs). */
export function lifecycleByRun(items: readonly CardLifecycle[]): Map<string, CardLifecycle> {
  const out = new Map<string, CardLifecycle>();
  for (const item of items) for (const runId of item.run_ids) out.set(runId, item);
  return out;
}

export const CLOSED_REASON_TEXT: Readonly<Record<string, string>> = {
  finished: "Đã đo xong",
  khong_ket_luan: "Không kết luận",
  /** D524 / D526: an approved card never executed, closed 14 days after its approval. */
  overdue: "Quá hạn",
};

function str(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

function outsideOf(raw: unknown): OutsideChange[] {
  if (!Array.isArray(raw)) return [];
  const out: OutsideChange[] = [];
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const r = item as Record<string, unknown>;
    const field = str(r.field);
    if (!field) continue;
    out.push({ field, value: str(r.value), at: str(r.at), planned: str(r.planned) });
  }
  return out;
}

function rowOf(raw: unknown): CardLifecycle | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const id = str(r.action_card_id);
  const state = str(r.state);
  const label = str(r.state_label);
  if (!id || !state || !label) return null;
  return {
    action_card_id: id,
    run_ids: Array.isArray(r.run_ids) ? r.run_ids.filter((v): v is string => typeof v === "string") : [],
    planned_start: str(r.planned_start),
    planned_end: str(r.planned_end),
    write_method: str(r.write_method),
    state,
    state_label: label,
    state_since: str(r.state_since),
    closed_at: str(r.closed_at),
    closed_reason: str(r.closed_reason),
    can_replan: r.can_replan === true,
    executed_at: str(r.executed_at),
    outside_changes: outsideOf(r.outside_changes),
  };
}

/** The list body (`{data: [...]}`), malformed rows dropped. */
export function parseLifecycleList(body: unknown): CardLifecycle[] {
  const data = (body as { data?: unknown } | null)?.data;
  if (!Array.isArray(data)) return [];
  return data.map(rowOf).filter((row): row is CardLifecycle => row !== null);
}
