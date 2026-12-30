import { render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ShopReportProvider } from "../../shop-report/shop-report-context";
import { createShopeeApi } from "../../shopee-analytics/client";
import { storeAuthSession } from "../../supabase-auth";
import { storeActiveShop } from "../../shop-session";
import { resetBootForTests, settleBootShop, startBootCalls } from "../boot";
import { scheduleIdlePrefetch, sellerApis, tabCalls, warmTabs } from "../prefetch";
import { clearAllCaches, sharedGet, warmCall, warmCount, writeCached } from "../store";

const ok = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });

function stubFetch(handler: (url: string) => unknown = () => ({})) {
  const calls: string[] = [];
  const fn = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    calls.push(url);
    return ok(handler(url));
  });
  vi.stubGlobal("fetch", fn);
  return { calls, fn };
}

afterEach(() => {
  vi.unstubAllGlobals();
  resetBootForTests();
  clearAllCaches();
  window.localStorage.clear();
  window.history.pushState({}, "", "/");
});

describe("B7d: idle prefetch of the other tabs", () => {
  let idle: Array<() => void>;
  beforeEach(() => {
    idle = [];
    Object.defineProperty(window, "requestIdleCallback", {
      configurable: true,
      value: (cb: () => void) => idle.push(cb),
    });
    Object.defineProperty(window, "cancelIdleCallback", { configurable: true, value: vi.fn() });
  });

  it("waits for the first tab to settle, then for the browser to be idle", () => {
    const start = vi.fn();
    scheduleIdlePrefetch(start);
    expect(idle).toHaveLength(0);
    writeCached("s|cs|{}|", { first: "tab settled" });
    expect(idle).toHaveLength(1);
    expect(start).not.toHaveBeenCalled();
    idle[0]();
    expect(start).toHaveBeenCalledTimes(1);
    writeCached("s|pt|x", {}); // a second settle does not schedule again
    expect(idle).toHaveLength(1);
  });

  it("prefetches Tổng quan, Phân tích, Quyết định and Dữ liệu shop; the screen then takes each answer without a second call", async () => {
    const { calls } = stubFetch();
    const apis = sellerApis({ token: "t", shopId: "s1" });
    warmTabs(["tong-quan", "phan-tich", "quyet-dinh", "du-lieu-shop"], apis);
    await waitFor(() => expect(warmCount()).toBeGreaterThanOrEqual(9));
    const path = (u: string) => u.replace(/\?.*/, "");
    const paths = new Set(calls.map(path));
    for (const p of [
      "/v1/demo/shopee/channel-split",
      "/v1/demo/shopee/channel-split/products",
      "/v1/demo/shopee/metric-view",
      "/v1/demo/shopee/kol-section",
      "/v1/demo/shopee/recommendations",
      "/v1/demo/shopee/recommendations/execution",
      "/v1/demo/shopee/matrix",
      "/v1/demo/shopee/recommendations/plan",
    ]) expect(paths).toContain(p);
    const made = calls.length;
    // the screen of Tổng quan asks with its default window: served from the warm answer
    const api = createShopeeApi({ base: "/v1/demo/shopee", token: "t", shopId: "s1" });
    await api.channelSplit({ period: "auto" }, null);
    await api.channelSplitProducts({ period: "auto" });
    expect(calls.length).toBe(made);
    // an answer is taken once: the next ask is a real call
    await api.channelSplit({ period: "auto" }, null);
    expect(calls.length).toBe(made + 1);
  });

  it("does not prefetch what the open tab just asked", async () => {
    const { calls } = stubFetch();
    const apis = sellerApis({ token: "t", shopId: "s1" });
    await apis.api.channelSplit({ period: "auto" }, null); // the open tab
    const before = calls.length;
    warmTabs(["tong-quan"], apis);
    await waitFor(() => expect(calls.length).toBeGreaterThan(before));
    expect(calls.slice(before).filter((u) => u.includes("/channel-split?"))).toHaveLength(0);
  });

  it("a failing prefetch call is simply not waiting", async () => {
    stubFetch();
    const fn = vi.fn(async () => new Response("{}", { status: 500 }));
    vi.stubGlobal("fetch", fn);
    warmTabs(["tong-quan"], sellerApis({ token: "t", shopId: "s1" }));
    await waitFor(() => expect(fn).toHaveBeenCalled());
    await waitFor(() => expect(warmCount()).toBe(0));
  });

  it("every tab has calls", () => {
    const apis = sellerApis({ token: "t", shopId: "s1" });
    for (const tab of ["tong-quan", "phan-tich", "quyet-dinh", "du-lieu-shop"] as const) expect(tabCalls(tab, apis).length).toBeGreaterThan(0);
  });
});

describe("B7e: boot waterfall", () => {
  function signIn(shopId: string) {
    storeAuthSession({ accessToken: "tok", refreshToken: null, expiresIn: null, tokenType: "bearer" });
    storeActiveShop({ id: shopId, name: "Shop" });
  }

  it("the data calls start with the stored shop id before shops/me and reviewer/me answer", async () => {
    signIn("shop-last");
    window.history.pushState({}, "", "/tong-quan");
    const { calls } = stubFetch();
    render(<ShopReportProvider loadShops={async () => []} loadAnalysis={async () => { throw new Error("n/a"); }}><span /></ShopReportProvider>);
    // synchronously after mount: the data calls are out, the shell's checks are not
    expect(calls.some((u) => u.startsWith("/v1/demo/shopee/channel-split"))).toBe(true);
    expect(calls.some((u) => u.startsWith("/v1/shops/me"))).toBe(false);
    await waitFor(() => expect(calls.some((u) => u.startsWith("/v1/shops/me"))).toBe(true));
    const first = (p: string) => calls.findIndex((u) => u.startsWith(p));
    expect(first("/v1/demo/shopee/channel-split")).toBeLessThan(first("/v1/shops/me"));
  });

  it("walk n15: a reload of a chosen window warms that window, so the screen's channel-split is one request", async () => {
    signIn("shop-last");
    window.history.pushState({}, "", "/tong-quan?ky=30d");
    const { calls } = stubFetch();
    expect(startBootCalls()).toBe("shop-last");
    const screen = createShopeeApi({ base: "/v1/demo/shopee", token: "tok", shopId: "shop-last" });
    await screen.channelSplit({ period: "30d" }, null);
    await screen.channelSplitProducts({ period: "30d" });
    const split = calls.filter((u) => u.startsWith("/v1/demo/shopee/channel-split?"));
    const products = calls.filter((u) => u.startsWith("/v1/demo/shopee/channel-split/products?"));
    expect(split).toHaveLength(1);
    expect(products).toHaveLength(1);
    expect(split[0]).toContain("period=30d");
  });

  it("walk n15: the idle prefetch warms the window on screen, carried to the other tabs", async () => {
    const { calls } = stubFetch();
    warmTabs(["tong-quan"], sellerApis({ token: "t", shopId: "s1" }), "?ky=90d");
    await waitFor(() => expect(calls.length).toBeGreaterThanOrEqual(2));
    expect(calls.every((u) => u.includes("period=90d"))).toBe(true);
  });

  it("each route starts its own tab's calls; an unknown route starts none", () => {
    signIn("shop-last");
    for (const [path, expected] of [
      ["/phan-tich", "/v1/demo/shopee/metric-view"],
      ["/decisions", "/v1/demo/shopee/recommendations"],
      ["/san-pham", "/v1/demo/shopee/matrix"],
    ] as const) {
      resetBootForTests();
      const { calls } = stubFetch();
      expect(startBootCalls({ pathname: path })).toBe("shop-last");
      expect(calls.some((u) => u.startsWith(expected))).toBe(true);
    }
    resetBootForTests();
    const { calls } = stubFetch();
    expect(startBootCalls({ pathname: "/settings" })).toBeNull();
    expect(calls).toHaveLength(0);
  });

  it("nothing starts without a session or a stored shop", () => {
    const { calls } = stubFetch();
    expect(startBootCalls({ pathname: "/tong-quan" })).toBeNull();
    storeAuthSession({ accessToken: "tok", refreshToken: null, expiresIn: null, tokenType: "bearer" });
    expect(startBootCalls({ pathname: "/tong-quan" })).toBeNull();
    expect(calls).toHaveLength(0);
  });

  it("the result is discarded when the shop check names another shop", async () => {
    signIn("shop-last");
    stubFetch();
    startBootCalls({ pathname: "/tong-quan" });
    await waitFor(() => expect(warmCount()).toBe(2));
    settleBootShop("shop-other");
    expect(warmCount()).toBe(0);
  });

  it("the result is kept when the shop check agrees", async () => {
    signIn("shop-last");
    stubFetch();
    startBootCalls({ pathname: "/tong-quan" });
    await waitFor(() => expect(warmCount()).toBe(2));
    settleBootShop("shop-last");
    expect(warmCount()).toBe(2);
  });
});

describe("a warm GET on the wire during a clear", () => {
  it("is not kept or handed to a screen afterwards; the next read fetches fresh", async () => {
    let release!: (v: string) => void;
    const slow = new Promise<string>((r) => (release = r));
    const id = { shop: "shop-a", request: "/x?p=1", kind: "figures" as const };
    const warmed = warmCall(() => sharedGet(id, () => slow));
    warmed.catch(() => undefined);
    expect(warmCount()).toBe(1);
    clearAllCaches(); // shop switch
    expect(warmCount()).toBe(0);
    release("from A");
    await expect(warmed).rejects.toThrow(/stale/);
    expect(warmCount()).toBe(0);
    const fetchFresh = vi.fn(async () => "fresh");
    await expect(sharedGet(id, fetchFresh)).resolves.toBe("fresh");
    expect(fetchFresh).toHaveBeenCalledTimes(1);
  });

  it("a screen that took the warm answer before the clear refetches when it turns stale", async () => {
    let release!: (v: string) => void;
    const slow = new Promise<string>((r) => (release = r));
    const id = { shop: "shop-a", request: "/y", kind: "figures" as const };
    warmCall(() => sharedGet(id, () => slow)).catch(() => undefined);
    const screen = sharedGet(id, async () => "fresh"); // takes the warm promise
    clearAllCaches();
    release("from A");
    await expect(screen).resolves.toBe("fresh");
  });
});
