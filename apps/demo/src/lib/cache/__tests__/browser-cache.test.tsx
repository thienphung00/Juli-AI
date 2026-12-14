import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { clearAuthSession, storeAuthSession } from "../../supabase-auth";
import { createShopeeApi } from "../../shopee-analytics/client";
import { useResource } from "../../shopee-analytics/use-resource";
import { clearActiveShop, storeActiveShop } from "../../shop-session";
import { createRecoApi } from "../../shopee-decisions/client";
import { applyCardWrite, cachedKeys, clearAllCaches, readCached } from "../store";

function deferred<T>() {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((r) => (resolve = r));
  return { promise, resolve };
}

describe("B7a: stale-while-revalidate cache in useResource", () => {
  it("a revisited key renders its last answer at once, then the refreshed one", async () => {
    const first = { n: 1 };
    const { unmount } = renderHook(() => useResource(() => Promise.resolve(first), "shopA|cs|{}|"));
    await waitFor(() => expect(readCached("shopA|cs|{}|")?.data).toBe(first));
    unmount();

    const second = deferred<{ n: number }>();
    const load = vi.fn(() => second.promise);
    const { result } = renderHook(() => useResource(load, "shopA|cs|{}|"));
    // hit: ready before the network answers, with the very same object (same numbers, no copy)
    expect(result.current).toEqual({ status: "ready", data: first });
    expect((result.current as { data: unknown }).data).toBe(first);
    // revalidate: the load still runs, and its answer replaces the shown one
    expect(load).toHaveBeenCalledTimes(1);
    await act(async () => second.resolve({ n: 2 }));
    await waitFor(() => expect(result.current).toEqual({ status: "ready", data: { n: 2 } }));
  });

  it("a key never seen starts in loading; another shop's key is another entry", async () => {
    renderHook(() => useResource(() => Promise.resolve({ shop: "A" }), "shopA|pl|{}"));
    await waitFor(() => expect(readCached("shopA|pl|{}")).toBeDefined());
    const pending = deferred<unknown>();
    const { result } = renderHook(() => useResource(() => pending.promise, "shopB|pl|{}"));
    expect(result.current).toEqual({ status: "loading" });
  });

  it("a refusal is still a state of its own after a cached answer", async () => {
    renderHook(() => useResource(() => Promise.resolve({ ok: 1 }), "shopA|sp|1|30d"));
    await waitFor(() => expect(readCached("shopA|sp|1|30d")).toBeDefined());
    const { result } = renderHook(() => useResource(() => Promise.reject(new Error("boom")), "shopA|sp|1|30d"));
    await waitFor(() => expect(result.current.status).toBe("refused"));
  });

  it("a shop switch clears the cache", async () => {
    storeActiveShop({ id: "shop-a", name: "A" });
    renderHook(() => useResource(() => Promise.resolve({ n: 1 }), "shop-a|cs|{}|"));
    await waitFor(() => expect(cachedKeys()).toContain("shop-a|cs|{}|"));
    act(() => storeActiveShop({ id: "shop-b", name: "B" }));
    expect(cachedKeys()).toEqual([]);
  });

  it("renaming the same shop keeps the cache; clearing the active shop empties it", async () => {
    storeActiveShop({ id: "shop-a", name: "A" });
    renderHook(() => useResource(() => Promise.resolve({ n: 1 }), "shop-a|cs|{}|"));
    await waitFor(() => expect(cachedKeys()).toContain("shop-a|cs|{}|"));
    storeActiveShop({ id: "shop-a", name: "A renamed" });
    expect(cachedKeys()).toContain("shop-a|cs|{}|");
    clearActiveShop();
    expect(cachedKeys()).toEqual([]);
  });

  it("logout clears the cache", async () => {
    storeAuthSession({ accessToken: "t", refreshToken: null, expiresIn: null, tokenType: "bearer" });
    renderHook(() => useResource(() => Promise.resolve({ n: 1 }), "shop-a|cs|{}|"));
    await waitFor(() => expect(cachedKeys()).toContain("shop-a|cs|{}|"));
    clearAuthSession();
    expect(cachedKeys()).toEqual([]);
  });
});

describe("B7c: write responses reach the cached card lists", () => {
  const list = (status: string) => ({ platform: "shopee", cards: [{ id: "c1", status }, { id: "c2", status: "pending" }], counts: { total: 2 } });

  it("an answer naming a listed card patches it at once and card resources refetch", async () => {
    const loadList = vi.fn(() => Promise.resolve(list("pending")));
    const { result } = renderHook(() => useResource(loadList, "s|list|0"));
    await waitFor(() => expect(result.current.status).toBe("ready"));
    act(() => applyCardWrite({ id: "c1", status: "approved" }));
    const shown = result.current as { status: "ready"; data: ReturnType<typeof list> };
    expect(shown.data.cards.map((c) => c.status)).toEqual(["approved", "pending"]);
    await waitFor(() => expect(loadList).toHaveBeenCalledTimes(2));
  });

  it("an answer that names no listed card invalidates the card resources", async () => {
    const loadList = vi.fn(() => Promise.resolve(list("pending")));
    const figures = vi.fn(() => Promise.resolve({ f: 1 }));
    renderHook(() => useResource(loadList, "s|list|0"));
    renderHook(() => useResource(figures, "s|cs|{}|"));
    await waitFor(() => expect(loadList).toHaveBeenCalledTimes(1));
    act(() => applyCardWrite({ id: "new-card", origin: "manual" }));
    await waitFor(() => expect(loadList).toHaveBeenCalledTimes(2));
    expect(figures).toHaveBeenCalledTimes(1);
  });

  it("the reco client applies the answer of approve; a what-if changes nothing", async () => {
    const fetchImpl = vi.fn(async (url: string) =>
      new Response(JSON.stringify(String(url).includes("whatif") ? { card: { id: "c1" } } : { id: "c1", status: "approved", approval_id: "a1" }), { status: 200 }),
    );
    const api = createRecoApi({ base: "/v1/demo/shopee/recommendations", token: "t", shopId: "s", fetchImpl: fetchImpl as unknown as typeof fetch });
    let server = "pending";
    const loadList = vi.fn(() => Promise.resolve(list(server)));
    const { result } = renderHook(() => useResource(loadList, "s|list|0"));
    await waitFor(() => expect(result.current.status).toBe("ready"));
    await api.whatif("c1", {});
    expect(loadList).toHaveBeenCalledTimes(1);
    server = "approved";
    await act(async () => void (await api.approve("c1", {})));
    expect((result.current as { data: ReturnType<typeof list> }).data.cards[0].status).toBe("approved");
    await waitFor(() => expect(loadList).toHaveBeenCalledTimes(2));
  });
});

describe("B7f: identical concurrent requests share one in-flight promise", () => {
  it("two consumers of the same matrix call make one fetch", async () => {
    const gate = deferred<void>();
    const fetchImpl = vi.fn(async () => {
      await gate.promise;
      return new Response(JSON.stringify({ products: [] }), { status: 200 });
    });
    const api = createShopeeApi({ base: "/v1/demo/shopee", token: "t", shopId: "s", fetchImpl: fetchImpl as unknown as typeof fetch });
    const q = { period: "30d", sort: "gmv", limit: 50 } as const;
    const a = api.matrix(q); // Quyết định
    const b = api.matrix(q); // Dữ liệu shop
    gate.resolve();
    const [ra, rb] = await Promise.all([a, b]);
    expect(fetchImpl).toHaveBeenCalledTimes(1);
    expect(ra).toBe(rb);
    // after it settled, the next ask goes to the network again (no hidden long-lived cache)
    await api.matrix(q);
    expect(fetchImpl).toHaveBeenCalledTimes(2);
  });

  it("a different shop or different params is a different request", async () => {
    const fetchImpl = vi.fn(async () => new Response("{}", { status: 200 }));
    const f = fetchImpl as unknown as typeof fetch;
    const a = createShopeeApi({ base: "/v1/demo/shopee", token: "t", shopId: "s1", fetchImpl: f });
    const b = createShopeeApi({ base: "/v1/demo/shopee", token: "t", shopId: "s2", fetchImpl: f });
    await Promise.all([a.matrix({ period: "30d" }), b.matrix({ period: "30d" }), a.matrix({ period: "7d" })]);
    expect(fetchImpl).toHaveBeenCalledTimes(3);
  });

  it("two useResource consumers with one key share one load", async () => {
    const gate = deferred<{ n: number }>();
    const load = vi.fn(() => gate.promise);
    renderHook(() => useResource(load, "s|pl|{}"));
    renderHook(() => useResource(load, "s|pl|{}"));
    await act(async () => gate.resolve({ n: 1 }));
    expect(load).toHaveBeenCalledTimes(1);
  });
});

afterEach(() => clearAllCaches());

describe("cache bounds and safety", () => {
  it("keeps at most MAX_CACHED_KEYS keys, evicting the least recently used", async () => {
    const { MAX_CACHED_KEYS, writeCached: put, readCached: get } = await import("../store");
    for (let i = 0; i < MAX_CACHED_KEYS; i++) put(`s|cs|${i}`, i);
    get("s|cs|0"); // touched: now the newest
    put("s|cs|new", "x");
    expect(cachedKeys()).toHaveLength(MAX_CACHED_KEYS);
    expect(get("s|cs|0")).toBeDefined();
    expect(get("s|cs|1")).toBeUndefined(); // the oldest untouched key went
    expect(get("s|cs|new")).toBeDefined();
  });

  it("a POST is never shared: two concurrent POSTs are two fetches", async () => {
    const gate = deferred<void>();
    const fetchImpl = vi.fn(async () => {
      await gate.promise;
      return new Response(JSON.stringify({ id: "c1", status: "approved", approval_id: "a" }), { status: 200 });
    });
    const api = createRecoApi({ base: "/v1/demo/shopee/recommendations", token: "t", shopId: "s", fetchImpl: fetchImpl as unknown as typeof fetch });
    const a = api.approve("c1", {});
    const b = api.approve("c1", {});
    gate.resolve();
    await Promise.all([a, b]);
    expect(fetchImpl).toHaveBeenCalledTimes(2);
  });

  it("a rejected shared GET is not cached: the next call refetches", async () => {
    const fetchImpl = vi
      .fn()
      .mockResolvedValueOnce(new Response("{}", { status: 500 }))
      .mockResolvedValue(new Response(JSON.stringify({ products: [] }), { status: 200 }));
    const api = createShopeeApi({ base: "/v1/demo/shopee", token: "t", shopId: "s", fetchImpl: fetchImpl as unknown as typeof fetch });
    await expect(api.matrix({ period: "30d" })).rejects.toBeDefined();
    await expect(api.matrix({ period: "30d" })).resolves.toEqual({ products: [] });
    expect(fetchImpl).toHaveBeenCalledTimes(2);
  });

  it("an answer that started before a shop switch is not written or shown after it", async () => {
    storeActiveShop({ id: "shop-a", name: "A" });
    const gate = deferred<{ n: number }>();
    const { result } = renderHook(() => useResource(() => gate.promise, "shop-a|cs|{}|"));
    act(() => storeActiveShop({ id: "shop-b", name: "B" }));
    await act(async () => gate.resolve({ n: 1 }));
    expect(cachedKeys()).toEqual([]);
    expect(result.current).toEqual({ status: "loading" });
  });
});
