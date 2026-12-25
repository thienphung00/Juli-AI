// @vitest-environment jsdom
// ETL-I4 keyword half (Q249): the pure part of the ShopeeAnalytics (SA) keyword-page reader. The
// fixture copies the SHAPE of the 2026-12-24 logged-out capture's server-rendered `#keyword-summary`
// card (work/batch-1222-w4-market-2/evidence/sa-keyword-capture-20261224.md) with invented values
// and an invented keyword only.
import { describe, expect, it } from "vitest";
import {
  buildSaKeywordPost,
  classifySaPlanner,
  decideSaKeywordPage,
  parseVnInt,
  pickSaKeywordDue,
  readSaKeywordCard,
  saKeywordEnabled,
  saKeywordPageUrl,
  saKeywordPlannerCall,
  saKeywordWallPost,
  saLimitModalVisible,
  type SaKeywordCard,
  type SaKeywordPlan,
} from "../src/platforms/shopee/sa-keyword";
import { SA_KEYWORD_DATASET, SA_KEYWORD_MAX_PER_DAY, SA_KEYWORD_PAGE_PATH, SA_ORIGIN } from "../src/platforms/shopee/config";

const raw = import.meta.glob(["./fixtures/sa-keyword/keyword-summary.html"], { query: "?raw", import: "default", eager: true }) as Record<string, string>;
const CARD = raw["./fixtures/sa-keyword/keyword-summary.html"] as string;
const T0 = Date.UTC(2026, 11, 24, 3, 0, 0); // 2026-12-24 10:00 GMT+7
const KW = "nồi chiên thử";

function page(html: string): Document {
  return new DOMParser().parseFromString(`<!doctype html><html><body><main>${html}</main></body></html>`, "text/html");
}

function okCard(): Extract<SaKeywordCard, { ok: true }> {
  const card = readSaKeywordCard(page(CARD));
  if (!card.ok) throw new Error(`fixture did not parse: ${card.reason}`);
  return card;
}

describe("SA keyword: the page", () => {
  it("opens the keyword page for a keyword (the only URL the keyword run opens)", () => {
    expect(SA_KEYWORD_PAGE_PATH).toBe("/vn/search/keyword");
    expect(saKeywordPageUrl("nồi chiên")).toBe(`${SA_ORIGIN}/vn/search/keyword?keyword=n%E1%BB%93i%20chi%C3%AAn`);
  });

  it("recognises only the page's own POST to /api/keyword_planner/", () => {
    expect(saKeywordPlannerCall("https://www.shopeeanalytics.com/api/keyword_planner/", "POST")).toBe(true);
    expect(saKeywordPlannerCall("/api/keyword_planner/", "post")).toBe(true);
    expect(saKeywordPlannerCall("/api/keyword_planner", "POST")).toBe(true);
    expect(saKeywordPlannerCall("/api/keyword_planner/", "GET")).toBe(false);
    expect(saKeywordPlannerCall("/api/market/index.php?q=x", "POST")).toBe(false);
    expect(saKeywordPlannerCall("https://evil.example/api/keyword_planner/", "POST")).toBe(false);
  });
});

describe("SA keyword: Vietnamese numbers (A1)", () => {
  it("reads thousands dots and plain digits; anything else is unreadable (null)", () => {
    expect(parseVnInt("18.100")).toBe(18_100);
    expect(parseVnInt("1.234.567")).toBe(1_234_567);
    expect(parseVnInt("880")).toBe(880);
    expect(parseVnInt(" 9.900 ")).toBe(9_900);
    expect(parseVnInt("0")).toBe(0);
    for (const bad of ["", "1,5", "12.30", "1.2345", "abc", "—", "1.000đ", "-5"]) expect(parseVnInt(bad)).toBeNull();
  });
});

describe("SA keyword: the #keyword-summary card (A1)", () => {
  it("reads every summary field and the related keywords with their volumes", () => {
    const card = okCard();
    expect(card.keyword).toBe(KW);
    expect(card.data).toEqual({
      volume: 12_300,
      difficulty: 64,
      difficulty_word: "trung bình",
      cpc_min: 512,
      cpc_max: 4_208,
      suggestions: 1_204,
      shown_count: 20,
      shown_total: 41_570,
      peak_month: "2026-11",
      updated_on: "2026-12-01",
      related: [
        { keyword: "nồi chiên thử a&b", volume: 8_100 },
        { keyword: "nồi chiên thử 5 lít", volume: 4_400 },
        { keyword: "nồi chiên thử mini", volume: 2_400 },
        { keyword: "nồi chiên thử điện tử", volume: 880 },
        { keyword: "noi chien thu", volume: 90 },
      ],
    });
  });

  it("counts a related keyword without a link (plain text) like a linked one", () => {
    const related = okCard().data.related;
    expect(related.find((r) => r.keyword === "nồi chiên thử điện tử")?.volume).toBe(880);
    expect(related.find((r) => r.keyword === "nồi chiên thử 5 lít")?.volume).toBe(4_400);
  });

  it("is drift when the card is missing", () => {
    expect(readSaKeywordCard(page("<p>Không có từ khóa khớp bộ lọc</p>"))).toEqual({ ok: false, reason: "keyword-summary" });
  });

  it("is drift when ul.kw-related is missing", () => {
    expect(readSaKeywordCard(page(CARD.replace('class="kw-related', 'class="other-list')))).toEqual({ ok: false, reason: "kw-related" });
  });

  it("keeps an empty related list (the list is there, with no keyword)", () => {
    const html = CARD.replace(/<ul class="kw-related([^"]*)">[\s\S]*<\/ul>/, '<ul class="kw-related$1"></ul>');
    const card = readSaKeywordCard(page(html));
    expect(card.ok && card.data.related).toEqual([]);
  });

  it("is drift on an unparseable number, never a 0", () => {
    const cases: [string, string, string][] = [
      ["12.300 lượt tìm kiếm", "12,3 nghìn lượt tìm kiếm", "volume"],
      ["<strong>64/100</strong>", "<strong>sáu tư/100</strong>", "difficulty"],
      ["512 – 4.208 đ", "512 – 4,2k đ", "cpc"],
      ["1.204 gợi ý", "1,2k gợi ý", "suggestions"],
      ["với tổng 41.570 lượt", "với tổng nhiều lượt", "shown"],
      ["tháng 11/2026", "tháng mười một", "peak_month"],
      ["Cập nhật 01/12/2026", "Cập nhật hôm qua", "updated_on"],
      ['<small class="text-muted">4.400</small>', '<small class="text-muted">4,4k</small>', "related"],
    ];
    for (const [from, to, reason] of cases) {
      expect(CARD.includes(from)).toBe(true);
      expect(readSaKeywordCard(page(CARD.replace(from, to)))).toEqual({ ok: false, reason });
    }
  });

  it("is drift when the monthly searches or the updated date are absent; an absent optional part is null", () => {
    expect(readSaKeywordCard(page(CARD.replace(/có khoảng[\s\S]*?mỗi tháng<\/strong>/, "")))).toEqual({ ok: false, reason: "volume" });
    expect(readSaKeywordCard(page(CARD.replace(/<small class="text-muted">Cập nhật[^<]*<\/small>/, "")))).toEqual({ ok: false, reason: "updated_on" });
    const noCpc = readSaKeywordCard(page(CARD.replace("giá thầu CPC khoảng 512 – 4.208 đ.", "")));
    expect(noCpc.ok && [noCpc.data.cpc_min, noCpc.data.cpc_max]).toEqual([null, null]);
    const noPeak = readSaKeywordCard(page(CARD.replace(/Nhu cầu cao nhất[^.]*\./, "")));
    expect(noPeak.ok && noPeak.data.peak_month).toBeNull();
  });

  it("refuses an impossible date or difficulty as drift", () => {
    expect(readSaKeywordCard(page(CARD.replace("01/12/2026", "31/02/2026")))).toEqual({ ok: false, reason: "updated_on" });
    expect(readSaKeywordCard(page(CARD.replace("tháng 11/2026", "tháng 13/2026")))).toEqual({ ok: false, reason: "peak_month" });
    expect(readSaKeywordCard(page(CARD.replace("64/100", "164/100")))).toEqual({ ok: false, reason: "difficulty" });
  });
});

describe("SA keyword: the wall (A2)", () => {
  it("sees the shown 'hết 5 lượt' limit modal, not a hidden one or a page that merely mentions it", () => {
    const modal = (attrs: string) => `<div class="modal ${attrs}"><div class="modal-body">Bạn đã dùng hết 5 lượt miễn phí hôm nay</div></div>`;
    expect(saLimitModalVisible(page(CARD + modal('show" style="display: block;')))).toBe(true);
    expect(saLimitModalVisible(page(CARD + '<div class="swal2-popup">Bạn đã dùng hết 5 lượt miễn phí hôm nay</div>'))).toBe(true);
    expect(saLimitModalVisible(page(CARD + modal('fade" style="display: none;')))).toBe(false);
    expect(saLimitModalVisible(page(CARD + "<p>Khách được 5 lượt miễn phí mỗi ngày.</p>"))).toBe(false);
    expect(saLimitModalVisible(page(CARD))).toBe(false);
  });

  it("reads the logged-out empty planner answer as 'no data', not a wall", () => {
    const empty = { cache: 0, traffics: { type: "line", data: { labels: [], datasets: [] } }, keywordtool: { total: 0, data: [] } };
    expect(classifySaPlanner(200, empty)).toEqual({ wall: null, empty: true });
    expect(classifySaPlanner(200, { keywordtool: { total: 2, data: [{ volume: 1 }, { volume: 2 }] } })).toEqual({ wall: null, empty: false });
  });

  it("reads a planner answer of another shape, or a refusing status, as the wall", () => {
    expect(classifySaPlanner(200, { status: "error", msg: "limit" })).toEqual({ wall: "limit", empty: false });
    expect(classifySaPlanner(200, null)).toEqual({ wall: "limit", empty: false }); // not JSON
    expect(classifySaPlanner(403, null)).toEqual({ wall: "captcha", empty: false });
    expect(classifySaPlanner(429, null)).toEqual({ wall: "rate", empty: false });
    expect(classifySaPlanner(503, null)).toEqual({ wall: "unavailable", empty: false });
    expect(classifySaPlanner(500, null)).toEqual({ wall: null, empty: false }); // the HTML decides
  });

  it("decides the page: the planner wall or the modal wins; an empty planner leaves it to the HTML", () => {
    const doc = page(CARD);
    expect(decideSaKeywordPage(doc, null)).toMatchObject({ wall: null, card: { ok: true } });
    expect(decideSaKeywordPage(doc, "limit")).toMatchObject({ wall: "limit" });
    const walled = page(CARD + '<div class="modal show" style="display:block">Bạn đã dùng hết 5 lượt miễn phí hôm nay</div>');
    expect(decideSaKeywordPage(walled, null)).toMatchObject({ wall: "limit" });
  });
});

describe("SA keyword: the post (A1, A2)", () => {
  it("posts the card's data on ok, with the read time as collected_at and the page's date kept in data", () => {
    const post = buildSaKeywordPost({ keyword: KW, wall: null, card: okCard(), capturedAt: T0, version: "0.3.51" });
    expect(post).toMatchObject({
      dataset: SA_KEYWORD_DATASET,
      keyword: KW,
      collected_at: "2026-12-24",
      captured_at: "2026-12-24T03:00:00.000Z",
      source_version: "0.3.51",
      outcome: "ok",
    });
    expect(SA_KEYWORD_DATASET).toBe("shopeeanalytics_keyword");
    expect(post.data?.updated_on).toBe("2026-12-01");
    expect(post.reason).toBeUndefined();
  });

  it("Q253: behind the lookup wall a card that still reads is stored as ok, marked data.walled", () => {
    const post = buildSaKeywordPost({ keyword: KW, wall: "limit", card: okCard(), capturedAt: T0, version: "0.3.51" });
    expect(post).toMatchObject({ outcome: "ok", reason: "limit" });
    expect(post.data).toEqual({ ...okCard().data, walled: true });
  });

  it("a page that is not walled says data.walled false", () => {
    const post = buildSaKeywordPost({ keyword: KW, wall: null, card: okCard(), capturedAt: T0, version: "0.3.51" });
    expect(post.data?.walled).toBe(false);
  });

  it("a walled page whose card does not read is still blocked, with no data", () => {
    const post = buildSaKeywordPost({ keyword: KW, wall: "limit", card: { ok: false, reason: "keyword-summary" }, capturedAt: T0, version: "0.3.51" });
    expect(post).toMatchObject({ outcome: "blocked", reason: "limit", data: null });
    expect(saKeywordWallPost(KW, T0, "0.3.51", "login")).toMatchObject({ outcome: "blocked", reason: "login", data: null });
  });

  it("a challenge, rate limit or outage stays blocked even when the card reads (not the lookup wall)", () => {
    for (const wall of ["captcha", "rate", "unavailable", "login"]) {
      const post = buildSaKeywordPost({ keyword: KW, wall, card: okCard(), capturedAt: T0, version: "0.3.51" });
      expect(post).toMatchObject({ outcome: "blocked", reason: wall, data: null });
    }
  });

  it("a card that did not parse is drift with no data", () => {
    const post = buildSaKeywordPost({ keyword: KW, wall: null, card: { ok: false, reason: "kw-related" }, capturedAt: T0, version: "0.3.51" });
    expect(post).toMatchObject({ outcome: "drift", reason: "kw-related", data: null });
  });

  it("a card for another keyword is an error, never stored", () => {
    const post = buildSaKeywordPost({ keyword: "bình thử khác", wall: null, card: okCard(), capturedAt: T0, version: "0.3.51" });
    expect(post).toMatchObject({ outcome: "error", reason: "keyword", data: null });
    // case and spacing do not make another keyword
    expect(buildSaKeywordPost({ keyword: "  NỒI chiên  thử ", wall: null, card: okCard(), capturedAt: T0, version: "0.3.51" }).outcome).toBe("ok");
  });
});

describe("SA keyword: the switch and the due list (A3)", () => {
  const PLAN: SaKeywordPlan = { enabled: true, max_per_product: 3, products: [], sa_keyword_enabled: true, sa_keyword_due: ["a", "b", "c", "d", "e", "f"] };

  it("is off unless sa_keyword_enabled is true (a missing field is off)", () => {
    const { sa_keyword_enabled: _drop, ...without } = PLAN;
    expect(saKeywordEnabled(PLAN)).toBe(true);
    for (const plan of [without, { ...PLAN, sa_keyword_enabled: false }, null, undefined]) {
      expect(saKeywordEnabled(plan as SaKeywordPlan | null)).toBe(false);
      if (plan) expect(pickSaKeywordDue(plan as SaKeywordPlan)).toEqual([]);
    }
  });

  it("opens exactly Juli's keyword due list, deduplicated, at most 4 a day", () => {
    expect(SA_KEYWORD_MAX_PER_DAY).toBe(4);
    expect(pickSaKeywordDue(PLAN)).toEqual(["a", "b", "c", "d"]);
    expect(pickSaKeywordDue(PLAN, 1)).toEqual(["a"]);
    expect(pickSaKeywordDue(PLAN, 0)).toEqual([]);
    expect(pickSaKeywordDue(PLAN, 9)).toEqual(["a", "b", "c", "d"]); // never above the daily cap
    expect(pickSaKeywordDue({ ...PLAN, sa_keyword_due: ["Nồi", " nồi ", "", 7 as unknown as string, "x"] })).toEqual(["Nồi", "x"]);
  });

  it("opens nothing when the list is missing, empty or not a list (no fallback to the market list)", () => {
    const { sa_keyword_due: _drop, ...without } = PLAN;
    const withMarket = { ...without, sa_enabled: true, sa_due_keywords: ["m"], due_keywords: ["m"] } as SaKeywordPlan;
    for (const plan of [withMarket, { ...PLAN, sa_keyword_due: [] }, { ...PLAN, sa_keyword_due: "a" as unknown as string[] }]) {
      expect(pickSaKeywordDue(plan)).toEqual([]);
    }
  });
});
