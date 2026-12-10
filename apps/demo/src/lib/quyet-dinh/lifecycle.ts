/**
 * Batch 9 (D418): a TikTok card's plan and lifecycle state as the backend stored them
 * (`GET /v1/demo/decisions/lifecycle`). Pure helpers only: no fetch here, so the sample
 * door can import it. Dates are shown dd/mm/yyyy; "today" is the Vietnamese day (UTC+7).
 */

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
}

const VN_OFFSET_MS = 7 * 60 * 60 * 1000;
const ISO_DAY = /^(\d{4})-(\d{2})-(\d{2})/;
const DD_MM_YYYY = /^(\d{2})\/(\d{2})\/(\d{4})$/;

/** "2026-12-05" (or a timestamp starting with it) → "05/12/2026"; empty for none. */
export function formatDdMmYyyy(iso: string | null | undefined): string {
  const match = iso ? ISO_DAY.exec(iso) : null;
  return match ? `${match[3]}/${match[2]}/${match[1]}` : "";
}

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
};

function str(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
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
  };
}

/** The list body (`{data: [...]}`), malformed rows dropped. */
export function parseLifecycleList(body: unknown): CardLifecycle[] {
  const data = (body as { data?: unknown } | null)?.data;
  if (!Array.isArray(data)) return [];
  return data.map(rowOf).filter((row): row is CardLifecycle => row !== null);
}
