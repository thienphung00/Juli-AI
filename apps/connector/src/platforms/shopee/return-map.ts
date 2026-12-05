// Returns / refunds / cancellations list (Seller Centre "Trả hàng / Hoàn tiền / Hủy"), batch-1204 T2.
//
// The page's own answer of /api/v4/seller_center/return/return_list/get_exceptional_case_list is kept
// IN THE PAGE through an allowlist (trimReturnList): only order_sn, return_id, request_solution_text,
// display_refund_amount, header.status_text_key and entity_type survive. The buyer object, the product
// items and the free-text reasons are never copied. The order number leaves the mapper only as
// `__order_id__` (the service worker swaps it for the shop's keyed `order_ref`, like every order reader).
//
// Status rule (capture 04/12 + addendum 3 of 05/12: cross counts of all 700 rows; owner decision #319).
// Meanings (owner): refunded_accepted = a refund GRANTED and the goods are COMING BACK (return in
// progress); refunded_not_received = the parcel is on its way back; returned = the goods are back and
// the buyer is refunded. A combination is mapped ONLY when its meaning supports it:
//   entity 1 (612 rows, "Hoan tien ngay" + request_refunded)            -> cancelled
//   entity 3 + validation (19 rows)                                      -> refunded_not_received
//   entity 2 + "Tra hang & Hoan tien" + request_refunded + return_info  (20 rows) -> decided by
//       return_info.logistics_status: goods arrived -> returned; goods still coming -> refunded_accepted;
//       any other / unseen value -> unresolved (the values are not recorded in the capture yet, so both
//       sets below are empty: every such row is unresolved until a capture fills them)
//   entity 2 + request_cancelled | dispute_rejected (6 + 2 + 1 rows)    -> keeps_own (request withdrawn /
//       rejected: no refund, the order keeps its own status)
//   everything else -> unresolved: refund WITHOUT return ("Hoan tien ngay", entity 2, 13 rows), entity 3
//       request_period_ended (18) and request_refunded (8), entity 4 request_approved (1), unseen
// `unresolved` is posted with its combination and COUNTED by combination; the line is not moved.
// `return_id` alone never means a return: it is present on every entity_type 2 row.

import { RAW_ORDER_ID } from "./affiliate-map";
import type { Mapped, Row } from "./map";
import { classify, payloadOf, type ReaderResponse } from "./reader";
import { gmt7Date } from "../../core/time";

export type ReturnStatus =
  | "cancelled"
  | "returned"
  | "refunded_accepted"
  | "refunded_not_received"
  | "keeps_own"
  | "unresolved";

const LIST_KEY = "exceptional_case_list";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Lower-case, no diacritics, `&` and punctuation folded to single spaces: "Trả hàng & Hoàn tiền" -> "tra hang hoan tien". */
function plain(value: unknown): string {
  return typeof value === "string"
    ? value
        .normalize("NFD")
        .replace(/[̀-ͯ]/g, "")
        .replace(/đ/g, "d")
        .replace(/Đ/g, "D")
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, " ")
        .trim()
    : "";
}

/**
 * return_info.logistics_status values PROVEN by a capture to mean "the goods arrived back at the seller" /
 * "the goods are still coming back". The 05/12 capture recorded only that 33 entity-2 rows carry return_info,
 * not the values: both sets are empty until a capture fills them (never a guessed number).
 */
export const RETURN_GOODS_ARRIVED: Set<string> = new Set();
export const RETURN_GOODS_COMING: Set<string> = new Set();

/** The last segment of the status key, lower-case: "x.y.request_refunded" -> "request_refunded". */
function keySuffix(statusKey: unknown): string {
  const key = typeof statusKey === "string" ? statusKey.toLowerCase() : "";
  return (key.split(".").pop() ?? "").replace(/[^a-z0-9_]/g, "");
}

/** The combination a row belongs to ("2|tra hang hoan tien|request_refunded"), for the counted log line. */
export function returnCombo(entityType: unknown, solution: unknown, statusKey: unknown): string {
  const type = Number.isFinite(Number(entityType)) ? String(Number(entityType)) : "x";
  return `${type}|${plain(solution).slice(0, 40)}|${keySuffix(statusKey).slice(0, 40)}`;
}

/** The mapped status of one case; `unresolved` (explicit, counted, never in_transit) when the meaning does not decide. */
export function returnStatusOf(
  entityType: unknown,
  solution: unknown,
  statusKey: unknown,
  returnInfo?: unknown,
): ReturnStatus {
  const type = Number(entityType);
  const text = plain(solution);
  const key = keySuffix(statusKey);
  if (type === 1) return "cancelled";
  if (type === 3 && key === "validation") return "refunded_not_received";
  if (type === 2 && text === "tra hang hoan tien" && key === "request_refunded" && isRecord(returnInfo)) {
    const logistics = returnInfo.logistics_status;
    const value = typeof logistics === "number" || typeof logistics === "string" ? String(logistics) : "";
    if (RETURN_GOODS_ARRIVED.has(value)) return "returned";
    if (RETURN_GOODS_COMING.has(value)) return "refunded_accepted";
    return "unresolved";
  }
  if (type === 2 && (key === "request_cancelled" || key === "dispute_rejected")) return "keeps_own";
  return "unresolved";
}

function listOf(body: unknown): unknown[] | undefined {
  const payload = payloadOf(body);
  const list = isRecord(payload) ? payload[LIST_KEY] : undefined;
  return Array.isArray(list) ? list : undefined;
}

/** Allowlist trim, run in the page: the six kept fields of every case, nothing else. */
export function trimReturnList(body: unknown): unknown {
  const list = listOf(body);
  if (!list) return { code: isRecord(body) ? (body.code ?? 0) : 0, data: { [LIST_KEY]: [] } };
  const kept = list.filter(isRecord).map((entry) => {
    const header = isRecord(entry.header) ? entry.header : {};
    return {
      order_sn: entry.order_sn,
      return_id: entry.return_id,
      request_solution_text: entry.request_solution_text,
      display_refund_amount: entry.display_refund_amount,
      entity_type: entry.entity_type,
      header: { status_text_key: header.status_text_key },
      // only the two state fields of return_info (numbers / short codes): no reason text, no buyer
      ...(isRecord(entry.return_info)
        ? { return_info: { status: entry.return_info.status, logistics_status: entry.return_info.logistics_status } }
        : {}),
    };
  });
  return { code: isRecord(body) ? (body.code ?? 0) : 0, data: { [LIST_KEY]: kept } };
}

function amount(value: unknown): number | undefined {
  const n = typeof value === "number" ? value : typeof value === "string" && /^\d+(\.\d+)?$/.test(value.trim()) ? Number(value) : NaN;
  return Number.isFinite(n) && n >= 0 ? n : undefined;
}

/** One post of the job: a row per case that has a mapped status. A list that cannot be found is drift. */
export function mapReturnList(responses: ReaderResponse[], capturedAt: number): Mapped {
  const today = gmt7Date(Math.floor(capturedAt / 1000));
  const base = { dataset: "order_returns" as const, endpoint: "return_list/get_exceptional_case_list", orderType: null, granularity: "period" as const, date: today, periodStart: today };
  const answers = responses.filter((r) => r.endpoint === "return_list" && classify(r.status, r.body) === "ok");
  const rows: Row[] = [];
  const seen = new Set<string>();
  let found = false;
  for (const response of answers) {
    const list = listOf(response.body);
    if (!list) continue;
    found = true;
    for (const entry of list) {
      if (!isRecord(entry)) continue;
      const header = isRecord(entry.header) ? entry.header : {};
      const status = returnStatusOf(entry.entity_type, entry.request_solution_text, header.status_text_key, entry.return_info);
      const sn = typeof entry.order_sn === "string" ? entry.order_sn.trim() : "";
      if (sn === "" || seen.has(sn)) continue;
      seen.add(sn);
      const row: Row = { [RAW_ORDER_ID]: sn, status, combo: returnCombo(entry.entity_type, entry.request_solution_text, header.status_text_key) };
      const refund = amount(entry.display_refund_amount);
      if (refund !== undefined) row.refund_amount = refund;
      if (entry.return_id !== undefined && entry.return_id !== null && String(entry.return_id) !== "") row.return_id = String(entry.return_id);
      rows.push(row);
    }
  }
  if (answers.length > 0 && !found) return { ...base, rows: [], drift: { unexpected: [], missing: [LIST_KEY] } };
  return { ...base, rows, drift: null };
}
