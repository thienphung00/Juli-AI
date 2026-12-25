// ShopeeAnalytics (SA) keyword page reader, pure parts (ETL-I4 keyword half, Q249, Q236; ADR-126
// "Keyword half"): which keywords to open, how to read the page's server-rendered `#keyword-summary`
// card, how to tell the wall from "no data", and the post contract the gateway dataset
// `shopeeanalytics_keyword` mirrors.
//
// Shape from the 2026-12-24 fresh-day logged-out capture
// (work/batch-1222-w4-market-2/evidence/sa-keyword-capture-20261224.md):
//  - the card's sentence: "có khoảng <n> lượt tìm kiếm mỗi tháng", "độ khó <n>/100 (<word>)",
//    "CPC khoảng <a> – <b> đ", "tìm thấy <n> gợi ý", "trong đó <n> từ khóa đang hiển thị với tổng
//    <n> lượt", "rơi vào tháng <m>/<yyyy>", "Cập nhật <dd>/<mm>/<yyyy>";
//  - `ul.kw-related > li`: the keyword (a link, or plain text) and its volume in `small`;
//  - numbers use "." for thousands;
//  - logged out, the page's POST /api/keyword_planner/ answers `keywordtool: {total: 0, data: []}`:
//    "no data", never volume 0. The wall (5 lookups used) is the "hết 5 lượt" modal and a short
//    planner answer of another shape (2026-12-23 capture: 670 bytes; its body was not captured).
//    Behind that wall the card is still served (2026-12-23 §4), so a card that reads is stored with
//    `data.walled: true` (Q253, owner 2026-12-24).
// Only the parsed fields below leave the page (the privacy cut, as sa-market.ts does).

import {
  SA_KEYWORD_DATASET,
  SA_KEYWORD_MAX_PER_DAY,
  SA_KEYWORD_MAX_RELATED,
  SA_KEYWORD_PAGE_PATH,
  SA_KEYWORD_PLANNER_PATH,
  SA_ORIGIN,
} from "./config";
import type { MarketPlan } from "./market";
import type { SaOutcome } from "./sa-market";
import { gmt7Date } from "../../core/time";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** Case, Unicode form and spacing do not make a second keyword (as Juli's `fold`). */
function foldKeyword(keyword: string): string {
  return keyword.normalize("NFC").trim().toLowerCase().replace(/\s+/g, " ");
}

// -- the contract (the gateway's `SaKeywordPost` mirrors these types) ------------------------------

export interface SaKeywordRelated {
  keyword: string;
  volume: number;
}

/** What the card says. A part the sentence leaves out is null, never 0. */
export interface SaKeywordData {
  /** Monthly searches of the keyword. */
  volume: number;
  /** n of "n/100". */
  difficulty: number | null;
  /** The word after the difficulty ("khó", "trung bình", ...). */
  difficulty_word: string | null;
  /** CPC range, whole VND. */
  cpc_min: number | null;
  cpc_max: number | null;
  /** "Công cụ tìm thấy <n> gợi ý liên quan". */
  suggestions: number | null;
  /** "<n> từ khóa đang hiển thị với tổng <m> lượt tìm mỗi tháng". */
  shown_count: number | null;
  shown_total: number | null;
  /** The peak month of the last 12, YYYY-MM. */
  peak_month: string | null;
  /** The page's own "Cập nhật" date, YYYY-MM-DD (the data's age; not the collected day). */
  updated_on: string;
  related: SaKeywordRelated[];
}

/** The post's data: the card, and whether it was read behind the lookup wall (Q253). */
export interface SaKeywordPostData extends SaKeywordData {
  /** True when the browser's 5 anonymous lookups were spent (planner wall or "hết 5 lượt" modal) but the card still read. */
  walled: boolean;
}

/** The card as the relay read it: the data, or the drift reason. */
export type SaKeywordCard = { ok: true; keyword: string | null; data: SaKeywordData } | { ok: false; reason: string };

/** One post per keyword to `POST /v1/ingest/shopee/shopeeanalytics_keyword`. */
export interface SaKeywordPost {
  dataset: typeof SA_KEYWORD_DATASET;
  keyword: string;
  /** The GMT+7 date of the Connector clock when the card was read. */
  collected_at: string;
  /** The same moment, ISO UTC. */
  captured_at: string;
  source_version: string;
  outcome: SaOutcome;
  /** Why it was not `ok`: limit | captcha | rate | unavailable | login | keyword-summary | kw-related | <field> | keyword | message | timeout. On a walled `ok` (Q253): `limit`. */
  reason?: string;
  /** The card's data; null unless `ok` (a wall without a card or a changed page is never stored as zero demand). */
  data: SaKeywordPostData | null;
}

/** Juli's keyword answer with the keyword half's switch and due list. */
export interface SaKeywordPlan extends MarketPlan {
  sa_enabled?: boolean;
  sa_due_keywords?: string[];
  /** The server switch: anything but `true` (a missing field included) means off. */
  sa_keyword_enabled?: boolean;
  /** The keyword half's own due list: the only keywords it opens; missing or empty opens nothing. */
  sa_keyword_due?: string[];
}

// -- the switch and the keywords ------------------------------------------------------------------

export function saKeywordEnabled(plan: SaKeywordPlan | null | undefined): boolean {
  return !!plan && plan.sa_keyword_enabled === true;
}

/**
 * The keywords to open now: exactly Juli's `sa_keyword_due` (own seeds, weekly, never-read first),
 * deduplicated, at most `room` and never more than SA_KEYWORD_MAX_PER_DAY. No fallback to the
 * market lists.
 */
export function pickSaKeywordDue(plan: SaKeywordPlan, room: number = SA_KEYWORD_MAX_PER_DAY): string[] {
  const cap = Math.max(0, Math.min(room, SA_KEYWORD_MAX_PER_DAY));
  if (!saKeywordEnabled(plan) || !Array.isArray(plan.sa_keyword_due) || cap === 0) return [];
  const picked: string[] = [];
  const seen = new Set<string>();
  for (const raw of plan.sa_keyword_due) {
    const keyword = typeof raw === "string" ? raw.trim() : "";
    const key = foldKeyword(keyword);
    if (!keyword || keyword.length > 200 || seen.has(key)) continue;
    seen.add(key);
    picked.push(keyword);
    if (picked.length >= cap) break;
  }
  return picked;
}

// -- the page -------------------------------------------------------------------------------------

/** The keyword page for a keyword (the only URL the keyword run opens). */
export function saKeywordPageUrl(keyword: string): string {
  return `${SA_ORIGIN}${SA_KEYWORD_PAGE_PATH}?keyword=${encodeURIComponent(keyword)}`;
}

/** Whether a request is the page's own POST to the keyword planner. */
export function saKeywordPlannerCall(rawUrl: string, method: string): boolean {
  if (method.toUpperCase() !== "POST") return false;
  try {
    const url = new URL(rawUrl, SA_ORIGIN);
    return url.origin === SA_ORIGIN && (url.pathname === SA_KEYWORD_PLANNER_PATH || `${url.pathname}/` === SA_KEYWORD_PLANNER_PATH);
  } catch {
    return false;
  }
}

/**
 * The planner answer -> the wall, or not. The logged-out `keywordtool: {total, data: []}` answer is
 * "no data" (`empty`), not a wall; it never decides the outcome (the HTML does). A refusing status,
 * or a 2xx answer without a `keywordtool.data` list (the short wall answer), is the wall.
 */
export function classifySaPlanner(httpStatus: number, body: unknown): { wall: string | null; empty: boolean } {
  if (httpStatus === 403) return { wall: "captcha", empty: false };
  if (httpStatus === 429) return { wall: "rate", empty: false };
  if (httpStatus === 503) return { wall: "unavailable", empty: false };
  if (httpStatus < 200 || httpStatus >= 300) return { wall: null, empty: false };
  const tool = isRecord(body) && isRecord(body.keywordtool) ? body.keywordtool : null;
  if (!tool || !Array.isArray(tool.data)) return { wall: "limit", empty: false };
  return { wall: null, empty: tool.data.length === 0 };
}

const LIMIT_TEXT = /hết\s+\d+\s+lượt/i;

/** The "Bạn đã dùng hết 5 lượt miễn phí hôm nay" modal is shown (a hidden template does not count). */
export function saLimitModalVisible(root: ParentNode): boolean {
  for (const el of Array.from(root.querySelectorAll<HTMLElement>(".modal, [role='dialog'], .swal2-popup, dialog"))) {
    if (!LIMIT_TEXT.test(el.textContent ?? "")) continue;
    if (el.hasAttribute("hidden") || el.getAttribute("aria-hidden") === "true" || el.style.display === "none") continue;
    if (el.matches(".swal2-popup, dialog[open]") || el.classList.contains("show") || el.classList.contains("in") || el.style.display === "block") return true;
  }
  return false;
}

// -- reading the card -----------------------------------------------------------------------------

/** "18.100" -> 18100, "880" -> 880; anything else (a decimal comma, a unit, a sign) -> null. */
export function parseVnInt(text: string): number | null {
  const t = text.trim();
  if (!/^\d{1,3}(?:\.\d{3})+$/.test(t) && !/^\d+$/.test(t)) return null;
  const n = Number(t.replace(/\./g, ""));
  return Number.isSafeInteger(n) ? n : null;
}

function isoDay(day: number, month: number, year: number): string | null {
  const d = new Date(Date.UTC(year, month - 1, day));
  if (d.getUTCFullYear() !== year || d.getUTCMonth() !== month - 1 || d.getUTCDate() !== day) return null;
  return d.toISOString().slice(0, 10);
}

function clean(text: string | null | undefined): string {
  return (text ?? "").normalize("NFC").replace(/\s+/g, " ").trim();
}

class Drift extends Error {}

/** A part of the sentence: absent (no trigger word) -> null; present but unreadable -> drift. */
function part<T>(sentence: string, trigger: string, pattern: RegExp, read: (m: RegExpMatchArray) => T | null, reason: string): T | null {
  if (!sentence.includes(trigger)) return null;
  const m = sentence.match(pattern);
  const value = m ? read(m) : null;
  if (value === null) throw new Drift(reason);
  return value;
}

function int(m: RegExpMatchArray, i: number): number | null {
  return parseVnInt(m[i] ?? "");
}

function readSentence(sentence: string): Omit<SaKeywordData, "related"> {
  const volume = part(sentence, "lượt tìm kiếm", /có khoảng (\S+) lượt tìm kiếm/, (m) => int(m, 1), "volume");
  if (volume === null) throw new Drift("volume");
  const difficulty = part(
    sentence,
    "độ khó",
    /độ khó (\S+?) ?\/ ?100(?: ?\(([^)]{1,40})\))?/,
    (m) => {
      const n = int(m, 1);
      return n !== null && n <= 100 ? { n, word: m[2] ? clean(m[2]) : null } : null;
    },
    "difficulty",
  );
  const cpc = part(
    sentence,
    "CPC",
    /CPC khoảng (\S+) ?[–—-] ?(\S+) ?đ/,
    (m) => {
      const lo = int(m, 1);
      const hi = int(m, 2);
      return lo !== null && hi !== null ? [lo, hi] : null;
    },
    "cpc",
  );
  const suggestions = part(sentence, "gợi ý", /tìm thấy (\S+) gợi ý/, (m) => int(m, 1), "suggestions");
  const shown = part(
    sentence,
    "đang hiển thị",
    /trong đó (\S+) từ khóa đang hiển thị với tổng (\S+) lượt/,
    (m) => {
      const count = int(m, 1);
      const total = int(m, 2);
      return count !== null && total !== null ? [count, total] : null;
    },
    "shown",
  );
  const peak = part(
    sentence,
    "cao nhất",
    /rơi vào tháng (\d{1,2})\/(\d{4})/,
    (m) => {
      const month = Number(m[1]);
      return month >= 1 && month <= 12 ? `${m[2]}-${String(month).padStart(2, "0")}` : null;
    },
    "peak_month",
  );
  const updated = sentence.match(/Cập nhật (\d{1,2})\/(\d{1,2})\/(\d{4})/);
  const updatedOn = updated ? isoDay(Number(updated[1]), Number(updated[2]), Number(updated[3])) : null;
  if (updatedOn === null) throw new Drift("updated_on");
  return {
    volume,
    difficulty: difficulty?.n ?? null,
    difficulty_word: difficulty?.word ?? null,
    cpc_min: cpc?.[0] ?? null,
    cpc_max: cpc?.[1] ?? null,
    suggestions,
    shown_count: shown?.[0] ?? null,
    shown_total: shown?.[1] ?? null,
    peak_month: peak,
    updated_on: updatedOn,
  };
}

function readRelated(list: Element): SaKeywordRelated[] {
  const out: SaKeywordRelated[] = [];
  for (const li of Array.from(list.querySelectorAll("li")).slice(0, SA_KEYWORD_MAX_RELATED)) {
    const small = li.querySelector("small");
    const volume = small ? parseVnInt(clean(small.textContent)) : null;
    const copy = li.cloneNode(true) as Element;
    copy.querySelector("small")?.remove();
    const keyword = clean(copy.textContent).slice(0, 200);
    if (volume === null || !keyword) throw new Drift("related");
    out.push({ keyword, volume });
  }
  return out;
}

/**
 * The `#keyword-summary` card -> its data, or `{ok: false, reason}` (drift): the card or
 * `ul.kw-related` missing, the monthly searches or the updated date missing, or a number that does
 * not read in the Vietnamese format. Never a 0 for something unread.
 */
export function readSaKeywordCard(root: ParentNode): SaKeywordCard {
  const card = root.querySelector("#keyword-summary");
  if (!card) return { ok: false, reason: "keyword-summary" };
  const paragraph = Array.from(card.querySelectorAll("p")).find((p) => (p.textContent ?? "").includes("lượt tìm")) ?? card.querySelector("p");
  const list = card.querySelector("ul.kw-related");
  try {
    const summary = readSentence(clean(paragraph?.textContent));
    if (!list) return { ok: false, reason: "kw-related" };
    const quoted = clean(paragraph?.querySelector("strong")?.textContent).replace(/^[“"']+|[”"']+$/g, "");
    return { ok: true, keyword: quoted || null, data: { ...summary, related: readRelated(list) } };
  } catch (err) {
    if (err instanceof Drift) return { ok: false, reason: err.message };
    throw err;
  }
}

/** The relay's verdict on the page: the wall (the planner's, else the modal), and the card. */
export function decideSaKeywordPage(root: ParentNode, plannerWall: string | null): { wall: string | null; card: SaKeywordCard } {
  return { wall: plannerWall ?? (saLimitModalVisible(root) ? "limit" : null), card: readSaKeywordCard(root) };
}

// -- the post -------------------------------------------------------------------------------------

function isCard(value: unknown): value is SaKeywordCard {
  if (!isRecord(value)) return false;
  if (value.ok === false) return typeof value.reason === "string";
  return value.ok === true && isRecord(value.data) && typeof value.data.volume === "number" && Array.isArray(value.data.related);
}

/** The wall of spent anonymous lookups (planner wall answer or the modal): the card is still served. */
const LOOKUP_WALL = "limit";

/**
 * The post for one keyword page.
 * - The lookup wall (`limit`) with a card that reads: `ok`, `data.walled: true`, reason `limit` (Q253:
 *   the server-rendered card does not use the quota). Without a readable card: `blocked`.
 * - Any other wall (challenge, rate limit, outage, login): `blocked`, card or not.
 * - No wall and a card that does not read: `drift`. A card for another keyword: `error`.
 */
export function buildSaKeywordPost(input: { keyword: string; wall: unknown; card: unknown; capturedAt: number; version: string }): SaKeywordPost {
  const { keyword, capturedAt, version } = input;
  const wall = typeof input.wall === "string" && input.wall ? input.wall.slice(0, 48) : null;
  if (wall !== null && wall !== LOOKUP_WALL) return post(keyword, capturedAt, version, "blocked", wall, null);
  if (!isCard(input.card)) return post(keyword, capturedAt, version, wall ? "blocked" : "error", wall ?? "message", null);
  const card = input.card;
  if (!card.ok) return wall ? post(keyword, capturedAt, version, "blocked", wall, null) : post(keyword, capturedAt, version, "drift", card.reason.slice(0, 48), null);
  if (card.keyword && foldKeyword(card.keyword) !== foldKeyword(keyword)) return post(keyword, capturedAt, version, "error", "keyword", null);
  return post(keyword, capturedAt, version, "ok", wall ?? undefined, { ...card.data, walled: wall !== null });
}

/** A post with no card to carry (a wall or a timeout seen on the tab). */
export function saKeywordWallPost(keyword: string, capturedAt: number, version: string, reason: string): SaKeywordPost {
  return post(keyword, capturedAt, version, "blocked", reason, null);
}

function post(keyword: string, capturedAt: number, version: string, outcome: SaOutcome, reason: string | undefined, data: SaKeywordPostData | null): SaKeywordPost {
  return {
    dataset: SA_KEYWORD_DATASET,
    keyword,
    collected_at: gmt7Date(Math.floor(capturedAt / 1000)),
    captured_at: new Date(capturedAt).toISOString(),
    source_version: version,
    outcome,
    ...(reason ? { reason } : {}),
    data: outcome === "ok" ? data : null,
  };
}
