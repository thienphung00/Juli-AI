// SCA-C1 wiring (Connector 0.3.53, Q263): the advisor run's page call. Service worker -> content script ->
// page hook (`advisor`), and back (`advisor-result`, matched by id), like a backfill day. The hook sends the GET from a
// Phân tích bán hàng tab with the session params the page used. Every value is synthetic.
import { describe, expect, it } from "vitest";
import { CHANNEL, SELLER_CENTRE_ORIGIN } from "../src/platforms/shopee/config";
import { isScAdvisorRequest, scAdvisorRequestUrl, type ScAdvisorRequest } from "../src/platforms/shopee/advisor";
import { ScAdvisorRelay, ScAdvisorScheduler, SC_ADVISOR_REPLY_TIMEOUT_MS, type ScAdvisorReply } from "../src/platforms/shopee/background/advisor";
import { isPageMessage } from "../src/platforms/shopee/content/messages";
import swSource from "../src/background/sw.ts?raw";
import hookSource from "../src/platforms/shopee/page/hook.ts?raw";
import contentSource from "../src/platforms/shopee/content/content.ts?raw";
import advisorSource from "../src/platforms/shopee/background/advisor.ts?raw";
import topKeywords from "./fixtures/readers/sc_advisor/top_keywords_3x30.json";
import competing5 from "./fixtures/readers/sc_advisor/competing_products_5.json";
import requests from "./fixtures/readers/sc_advisor/competing_requests.json";

const SESSION = { SPC_CDS: "00000000-0000-4000-8000-000000000000", SPC_CDS_VER: "2" };
const TOKEN = { token: "jci_x", token_id: "t1", shop_id: "5b0c1d2e-3f40-4a51-8b62-7c83d94e0a15", platform: "shopee", expires_at: "2027-01-10T00:00:00Z", rotate_after: "2026-12-01T00:00:00Z" };

/** A fake Chrome around the relay: tabs, the messages sent to them, a hook that answers (or not), the timers. */
function relayWith(options: { tabs: number[]; answer?: (tabId: number, request: ScAdvisorRequest) => ScAdvisorReply | null }) {
  const sent: { tabId: number; message: { type: string; request: ScAdvisorRequest } }[] = [];
  const timers: (() => void)[] = [];
  let charged = 0;
  let n = 0;
  const relay: ScAdvisorRelay = new ScAdvisorRelay({
    sellerCentreTabs: async () => options.tabs,
    send: async (tabId, message) => {
      const msg = message as { type: string; request: ScAdvisorRequest };
      sent.push({ tabId, message: msg });
      const reply = options.answer?.(tabId, msg.request);
      // the content script relays the hook's answer a moment later
      if (reply) queueMicrotask(() => relay.onResult({ ...reply, id: msg.request.id }));
    },
    charge: async () => {
      charged += 1;
    },
    later: (_ms, fn) => void timers.push(fn),
    newId: () => `req-${++n}`,
  });
  return { relay, sent, timers, charged: () => charged };
}

describe("the message route: service worker -> hook -> service worker", () => {
  it("sends {type: advisor, request} to a Seller Centre tab and resolves with the hook's answer, matched by id", async () => {
    const ctx = relayWith({ tabs: [7], answer: () => ({ status: "done", http: 200, body: competing5 }) });
    const params = { itemid: "20000000001", l2catid: "100201", l3catid: "100301" };
    expect(await ctx.relay.call("competing", params)).toEqual({ status: 200, body: competing5 });
    expect(ctx.sent).toEqual([{ tabId: 7, message: { type: "advisor", request: { id: "req-1", endpoint: "competing", params } } }]);
    expect(ctx.charged()).toBe(1); // one request on the shop's daily budget
    // a stale or unknown reply changes nothing
    expect(ctx.relay.onResult({ id: "req-1", status: "done" })).toBe(false);
    expect(ctx.relay.onResult({ id: 5 })).toBe(false);
  });

  it("the content script accepts the hook's advisor-result kind (origin- and channel-checked) and relays both ways", () => {
    const event = { source: "self", origin: SELLER_CENTRE_ORIGIN, data: { channel: CHANNEL, kind: "advisor-result", id: "req-1" } };
    expect(isPageMessage(event, "self", SELLER_CENTRE_ORIGIN, CHANNEL)).toBe(true);
    expect(isPageMessage({ ...event, origin: "https://shopee.vn" }, "self", SELLER_CENTRE_ORIGIN, CHANNEL)).toBe(false);
    expect(contentSource).toContain('msg?.type === "advisor"');
    expect(contentSource).toContain('kind: "advisor", request: msg.request');
    expect(contentSource).toContain('type: "advisor-result", id: data.id');
  });

  it("the service worker routes advisor-result to the relay and runs the advisor on the market alarm, no beat of its own", () => {
    expect(swSource).toContain('msg.type === "advisor-result"');
    expect(swSource).toContain("advisorRelay.onResult(");
    expect(swSource).toMatch(/alarm\.name === MARKET_RUN_ALARM\) void advisor\.tick\(\)/);
    expect(swSource).not.toMatch(/alarms\.create\([^)]*ADVISOR/i);
    // the hook answers advisor requests only from a data page with a learned session, through the unwrapped fetch
    expect(hookSource).toContain('data.kind === "advisor" && isScAdvisorRequest(data.request)');
    expect(hookSource).toMatch(/if \(!inDatacenter\(\) \|\| !hasSession\(\)\) return replyAdvisor\(request\.id, "needs_data_page"\)/);
  });
});

describe("the hook's request, built from the fixtures", () => {
  it("Cạnh Tranh: the read's path, the own item's three ids and the page's session params, nothing else", () => {
    for (const r of requests.requests) {
      const request = { id: "req-1", endpoint: "competing" as const, params: { itemid: String(r.itemid), l2catid: String(r.l2catid), l3catid: String(r.l3catid) } };
      expect(isScAdvisorRequest(request)).toBe(true);
      const url = new URL(scAdvisorRequestUrl(SELLER_CENTRE_ORIGIN, request, SESSION));
      expect(url.origin + url.pathname).toBe(`${SELLER_CENTRE_ORIGIN}/api/mydata/v4/seller-coach/seller-competing-products/`);
      expect(Object.fromEntries(url.searchParams)).toEqual({ ...request.params, ...SESSION });
    }
  });

  it("Top Từ Khóa: no query besides the session params", () => {
    const request = { id: "req-2", endpoint: "top_keywords" as const, params: {} };
    expect(isScAdvisorRequest(request)).toBe(true);
    expect(scAdvisorRequestUrl(SELLER_CENTRE_ORIGIN, request, SESSION)).toBe(
      `${SELLER_CENTRE_ORIGIN}/api/mydata/v3/seller-coach/top-keyword/overview/?SPC_CDS=${SESSION.SPC_CDS}&SPC_CDS_VER=2`,
    );
  });

  it("anything else is dropped by the hook: an unknown read, an extra or missing key, a non-digit id, a bad request id", () => {
    const ok = { itemid: "1", l2catid: "2", l3catid: "3" };
    for (const bad of [
      { id: "r", endpoint: "trending", params: {} },
      { id: "r", endpoint: "competing", params: { ...ok, keyword: "x" } },
      { id: "r", endpoint: "competing", params: { itemid: "1", l2catid: "2" } },
      { id: "r", endpoint: "competing", params: { ...ok, itemid: "1;drop" } },
      { id: "r", endpoint: "top_keywords", params: { page: "2" } },
      { id: "bad id!", endpoint: "top_keywords", params: {} },
      { id: "r", endpoint: "toString", params: {} },
      null,
    ]) {
      expect(isScAdvisorRequest(bad)).toBe(false);
    }
  });
});

describe("no logged-in Seller Centre tab: a quiet skip", () => {
  it("no tab at all: nothing sent, not_logged_in", async () => {
    const ctx = relayWith({ tabs: [] });
    expect(await ctx.relay.call("top_keywords", {})).toBe("not_logged_in");
    expect(ctx.sent).toEqual([]);
    expect(ctx.charged()).toBe(0);
  });

  it("tabs that are not on a data page with a session (needs_data_page) are passed over; none left: not_logged_in", async () => {
    const ctx = relayWith({ tabs: [3, 4], answer: (tabId) => (tabId === 3 ? { status: "needs_data_page" } : { status: "done", http: 200, body: topKeywords }) });
    expect(await ctx.relay.call("top_keywords", {})).toEqual({ status: 200, body: topKeywords });
    const none = relayWith({ tabs: [3], answer: () => ({ status: "needs_data_page" }) });
    expect(await none.relay.call("top_keywords", {})).toBe("not_logged_in");
    expect(none.charged()).toBe(0);
  });

  it("a tab that never answers times out to not_logged_in", async () => {
    const ctx = relayWith({ tabs: [9] });
    const pending = ctx.relay.call("top_keywords", {});
    await Promise.resolve();
    await Promise.resolve();
    expect(ctx.timers).toHaveLength(1);
    expect(SC_ADVISOR_REPLY_TIMEOUT_MS).toBeGreaterThan(0);
    ctx.timers[0]?.();
    expect(await pending).toBe("not_logged_in");
  });

  it("the run through the relay with no tab: not_logged_in, nothing posted, no report, tried again later", async () => {
    const run = runWith({ tabs: [], plan: { sc_enabled: true, sc_keywords_due: true, sc_due_items: [] } });
    expect(await run.scheduler.tick()).toBe("not_logged_in");
    expect(run.posts).toEqual([]);
    expect(run.reports).toEqual([]);
    expect(await run.scheduler.tick()).toBe("not_logged_in");
  });
});

describe("the server's switch", () => {
  it("sc_enabled false: no page call at all", async () => {
    const run = runWith({ tabs: [7], plan: { sc_enabled: false, sc_keywords_due: true, sc_due_items: requests.requests } });
    expect(await run.scheduler.tick()).toBe("disabled");
    expect(run.relaySent()).toEqual([]);
  });
});

describe("verify round 3: the drift report, the budget, the busy check and the login redirect are wired", () => {
  it("F1: a drift goes to the gateway's reportDrift (POST /v1/ingest/status) with the running version", () => {
    expect(swSource).toContain("reportDrift: async (token, dataset, endpoint, drift) => void (await gateway.reportDrift(token, dataset, MANIFEST_VERSION, endpoint, drift))");
  });

  it("F5: the advisor asks the shop's daily read budget (readerRequestsLeft) before a call", () => {
    // 0.3.55: the same budget, minus the hole-day re-read's reserve (holeRereadHold)
    expect(swSource).toMatch(/budgetLeft: async \(\) => \{[^}]*readerRequestsLeft\(state, day\) - holeRereadHold\(state, day\)/s);
    expect(swSource).toMatch(/const state = await loadShopeeState\(chrome\.storage\.local\)/);
  });

  it("F7: a market run in flight holds the advisor too", () => {
    // the advisor's own block (another scheduler's line holds the same words)
    const block = swSource.slice(swSource.indexOf("new ScAdvisorScheduler("), swSource.indexOf("function registerSaScripts"));
    expect(block).toMatch(/otherBusy: async \(\) => \(await scheduler\.isBusy\(\)\) \|\| \(await connector\.backfillInFlight\(\)\) \|\| \(await market\.isBusy\(\)\)/);
  });

  it("F2: the hook flags an answer redirected off /api/ (the login page) and the content script relays the flag", async () => {
    expect(hookSource).toMatch(/response\.redirected && !new URL\(response\.url, SELLER_CENTRE_ORIGIN\)\.pathname\.startsWith\("\/api\/"\)/);
    expect(hookSource).toContain('return replyAdvisor(request.id, "done", response.status, null, true);');
    expect(contentSource).toContain("login: data.login === true");
    // the relay passes it through to the run, which reads it as not logged in
    const ctx = relayWith({ tabs: [7], answer: () => ({ status: "done", http: 200, body: null, login: true }) });
    expect(await ctx.relay.call("top_keywords", {})).toEqual({ status: 200, body: null, login: true });
  });
});

describe("repo split (D684 rule 6): the advisor talks to Juli only through the gateway client", () => {
  it("no URL literal, no fetch of its own in the advisor run; the sink is the /v1/ingest client", () => {
    expect(advisorSource).not.toMatch(/https?:\/\//);
    expect(advisorSource).not.toMatch(/\bfetch\(/);
    expect(swSource).toContain("post: async (token, dataset, body) => void (await gateway.post(token, dataset, body))");
    expect(swSource).toContain("plan: async (token) => (await gateway.marketKeywords(token)) as ScAdvisorPlan | null");
  });
});

class MemoryStorage {
  data: Record<string, unknown> = {};
  async get(keys?: string | string[] | null) {
    const list = keys == null ? Object.keys(this.data) : Array.isArray(keys) ? keys : [keys];
    return Object.fromEntries(list.filter((k) => this.data[k] != null).map((k) => [k, this.data[k]]));
  }
  async set(items: Record<string, unknown>) {
    Object.assign(this.data, items);
  }
}

function runWith(options: { tabs: number[]; plan: Record<string, unknown> }) {
  const relay = relayWith({ tabs: options.tabs, answer: () => ({ status: "done", http: 200, body: topKeywords }) });
  const storage = new MemoryStorage();
  storage.data.token = TOKEN;
  const posts: unknown[] = [];
  const reports: unknown[] = [];
  const scheduler = new ScAdvisorScheduler({
    storage,
    plan: async () => options.plan,
    call: (endpoint, params) => relay.relay.call(endpoint, params),
    sink: {
      post: async (_t, dataset, body) => void posts.push({ dataset, body }),
      reportDrift: async () => undefined,
      reportTick: async (report) => void reports.push(report),
    },
    budgetLeft: async () => 500,
    otherBusy: async () => false,
    version: "0.3.53",
    now: () => Date.UTC(2026, 11, 21, 2, 0, 0),
    pause: async () => undefined,
  });
  return { scheduler, posts, reports, relaySent: () => relay.sent };
}
