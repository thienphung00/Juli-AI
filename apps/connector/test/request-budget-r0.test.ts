// R0.N6 (G-SPEED): a 150-product shop costs a counted number of requests; the gap and jitter limits stay; a CAPTCHA or a
// 429 stops the whole read. Fixtures synthetic.
import { describe, expect, it } from "vitest";
import { MAX_REQUEST_JITTER_MS, MIN_REQUEST_GAP_MS } from "../src/platforms/shopee/config";
import { type FetchedReaderResponse, pollingWaitFor, type ReaderEnv, type ReaderRequest, runReaderJob } from "../src/platforms/shopee/reader";
import { L1_SOURCES } from "../src/platforms/shopee/map";
import { Pacer } from "../src/platforms/shopee/runner";

const PRODUCTS = 150;

function harness(handler: (r: ReaderRequest, page: number) => { status?: number; body?: unknown }) {
  let clock = Date.UTC(2026, 11, 15, 3, 0, 0);
  const sent: { at: number; url: string }[] = [];
  const sleep = async (ms: number) => {
    clock += ms;
  };
  const now = () => clock;
  const env: ReaderEnv = {
    origin: "https://banhang.shopee.vn",
    pacer: new Pacer({ sleep, now, random: () => 0.99 }),
    now,
    session: () => ({ SPC_CDS: "s", SPC_CDS_VER: "2" }),
    hasSession: () => true,
    template: () => undefined,
    waitFor: pollingWaitFor(sleep, now),
    fetch: async (request): Promise<FetchedReaderResponse> => {
      sent.push({ at: clock, url: request.url });
      const page = Number(new URL(request.url, "https://x").searchParams.get("page_num") ?? "1");
      const answer = handler(request, page);
      return { status: answer.status ?? 200, text: async () => JSON.stringify(answer.body ?? null) };
    },
    pathname: () => "/datacenter/product/performance",
  };
  return { env, sent };
}
const list = (n: number, from: number) => ({ code: 0, msg: "ok", result: { item: Array.from({ length: n }, (_, i) => ({ item_id: from + i, name: `P${from + i}`, sales: 1 })) } });
const pageRows = (page: number, total: number) => Math.max(0, Math.min(10, total - (page - 1) * 10));

describe("R0.N6 request budget with 150 products", () => {
  it("counts the requests of one day: 16 item_performance pages (15 full + 1 empty) + one page per source for a small source", async () => {
    const h = harness((r, page) => (r.endpoint === "item_performance" ? { body: list(pageRows(page, PRODUCTS), (page - 1) * 10 + 1) } : { body: list(pageRows(page, 3), 1) }));
    const outcome = await runReaderJob({ id: "item_lists", days: ["2026-12-10"] }, h.env);
    expect(outcome.status).toBe("done");
    const performance = h.sent.filter((s) => s.url.includes("product/performance"));
    expect(performance).toHaveLength(16);
    expect(h.sent.length).toBe(16 + L1_SOURCES.length); // item_by_source: one short page per source
    expect(h.sent.length).toBeLessThanOrEqual(21);
  });

  it("keeps the gap: every request at least the minimum gap after the previous one, jitter inside its cap", async () => {
    const h = harness((r, page) => ({ body: list(pageRows(page, PRODUCTS), (page - 1) * 10 + 1) }));
    await runReaderJob({ id: "item_lists", days: ["2026-12-10"] }, h.env);
    for (let i = 1; i < h.sent.length; i += 1) {
      const gap = (h.sent[i] as { at: number }).at - (h.sent[i - 1] as { at: number }).at;
      expect(gap).toBeGreaterThanOrEqual(MIN_REQUEST_GAP_MS);
      expect(gap).toBeLessThanOrEqual(MIN_REQUEST_GAP_MS + MAX_REQUEST_JITTER_MS);
    }
  });

  it("a 429 stops every following request of the read", async () => {
    const h = harness((_r, page) => (page === 3 ? { status: 429, body: null } : { body: list(10, (page - 1) * 10 + 1) }));
    const outcome = await runReaderJob({ id: "item_lists", days: ["2026-12-10", "2026-12-09"] }, h.env);
    expect(outcome.status).not.toBe("done");
    expect(h.sent).toHaveLength(3);
  });

  it("a CAPTCHA page stops the read at once", async () => {
    const h = harness((_r, page) => (page === 2 ? { status: 403, body: { error: 90309999 } } : { body: list(10, (page - 1) * 10 + 1) }));
    const outcome = await runReaderJob({ id: "item_lists", days: ["2026-12-10"] }, h.env);
    expect(outcome.status).not.toBe("done");
    expect(h.sent).toHaveLength(2);
  });
});
