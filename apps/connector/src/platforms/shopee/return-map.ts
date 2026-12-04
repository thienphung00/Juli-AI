// Returns / refunds / cancellations list (Seller Centre "Trả hàng / Hoàn tiền / Hủy"), batch-1204 T2.
//
// The page's own answer of /api/v4/seller_center/return/return_list/get_exceptional_case_list is kept
// IN THE PAGE through an allowlist (trimReturnList): only order_sn, return_id, request_solution_text,
// display_refund_amount, header.status_text_key and entity_type survive. The buyer object, the product
// items and the free-text reasons are never copied. The order number leaves the mapper only as
// `__order_id__` (the service worker swaps it for the shop's keyed `order_ref`, like every order reader).
//
// Status rule (04/12 capture, tab-level counts; read from the page, NOT from Shopee docs). The key is
// (entity_type, request_solution_text, status_text_key suffix); the capture gave the three tabs'
// marginal counts, not the cross counts, so a combination it cannot decide stays an EXPLICIT status:
//   entity 1 (any solution / key)                              -> cancelled           (Hủy tab, 40 of 40)
//   entity 2 + "Trả hàng & Hoàn tiền" + request_refunded       -> returned
//   entity 2 + "Hoàn tiền ngay" + request_refunded             -> refunded_accepted   (refund granted, no goods back)
//   entity 3|4 + validation                                    -> refunded_not_received (13 rows, "Chờ bạn xác nhận hàng trả về")
//   entity 2|3|4 + request_cancelled | dispute_rejected        -> keeps_own  (request withdrawn / rejected: no refund,
//                                                                 the order keeps the status its own page gives)
//   everything else (entity 3|4 + request_refunded / request_period_ended / request_approved, an unseen
//   entity_type, a missing field)                              -> unresolved (posted and counted, the line is not moved)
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

/** The mapped status of one case; `unresolved` (explicit, counted, never in_transit) when the capture cannot decide. */
export function returnStatusOf(entityType: unknown, solution: unknown, statusKey: unknown): ReturnStatus {
  const type = Number(entityType);
  const text = plain(solution);
  const key = typeof statusKey === "string" ? statusKey.toLowerCase() : "";
  if (type === 1) return "cancelled";
  const end = (suffix: string) => key.endsWith(suffix);
  if (type === 2 && text === "tra hang hoan tien" && end("request_refunded")) return "returned";
  if (type === 2 && text === "hoan tien ngay" && end("request_refunded")) return "refunded_accepted";
  if ((type === 3 || type === 4) && end("validation")) return "refunded_not_received";
  if ([2, 3, 4].includes(type) && (end("request_cancelled") || end("dispute_rejected"))) return "keeps_own";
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
      const status = returnStatusOf(entry.entity_type, entry.request_solution_text, header.status_text_key);
      const sn = typeof entry.order_sn === "string" ? entry.order_sn.trim() : "";
      if (sn === "" || seen.has(sn)) continue;
      seen.add(sn);
      const row: Row = { [RAW_ORDER_ID]: sn, status };
      const refund = amount(entry.display_refund_amount);
      if (refund !== undefined) row.refund_amount = refund;
      if (entry.return_id !== undefined && entry.return_id !== null && String(entry.return_id) !== "") row.return_id = String(entry.return_id);
      rows.push(row);
    }
  }
  if (answers.length > 0 && !found) return { ...base, rows: [], drift: { unexpected: [], missing: [LIST_KEY] } };
  return { ...base, rows, drift: null };
}
