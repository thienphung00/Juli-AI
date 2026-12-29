import { DEMO_EXPORTS_BASE, DEMO_SHOPEE_BASE, createShopeeApi, type ShopeeApi } from "../shopee-analytics/client";
import { readMetricParams } from "../shopee-analytics/metric-view";
import { readWindow } from "../shopee-analytics/params";
import { DEMO_RECO_BASE, createRecoApi, type RecoApi } from "../shopee-decisions/client";
import { createPlanApi, planEnabled } from "../shopee-decisions/plan-client";
import type { PlanApi } from "../shopee-decisions/plan-types";
import { subscribeCache, warmCall } from "./store";

/**
 * Reading ahead (batch-8, tb4): the calls a tab makes with its default view, started before the
 * person opens it. Two users: the boot (the tab being opened, at t=0 with the last-used shop) and the
 * idle prefetch (the other tabs, once the first one has settled). Each call is made through the same
 * client the screen uses, so the screen finds the answer waiting and takes it once; a failed call is
 * simply not waiting. No figure is computed here.
 */

export interface SellerApis {
  readonly api: ShopeeApi;
  readonly reco: RecoApi;
  readonly plan: PlanApi | null;
}

export function sellerApis(options: { token: string; shopId: string; fetchImpl?: typeof fetch }): SellerApis {
  const { token, shopId, fetchImpl } = options;
  return {
    api: createShopeeApi({ base: DEMO_SHOPEE_BASE, token, shopId, fetchImpl }),
    reco: createRecoApi({ base: DEMO_RECO_BASE, token, shopId, fetchImpl }),
    plan: planEnabled()
      ? createPlanApi({ base: DEMO_RECO_BASE, exportsBase: DEMO_EXPORTS_BASE, stock: true, token, shopId, fetchImpl })
      : null,
  };
}

export type Tab = "tong-quan" | "phan-tich" | "quyet-dinh" | "du-lieu-shop";

/** The products the builder and Quyết định list (same params the decisions host asks for). */
const PRODUCTS_QUERY = { period: "30d", sort: "gmv", limit: 50 } as const;

/**
 * What a tab asks for when it opens with the window of `search` (the page's query string: a reload of
 * `?ky=30d` opens on 30 days and the window is carried to the next tab), else the default window, and
 * the default metric. Warming another window than the screen's sends a second request beside the
 * screen's own (walk n15: channel-split twice at 43-45 s each).
 */
export function tabCalls(tab: Tab, apis: SellerApis, search = ""): ReadonlyArray<() => Promise<unknown>> {
  const q = readWindow(new URLSearchParams(search)).query;
  switch (tab) {
    case "tong-quan":
      return [() => apis.api.channelSplitProducts(q), () => apis.api.channelSplit(q, null)];
    case "phan-tich": {
      const sel = readMetricParams(new URLSearchParams());
      return [() => apis.api.metricView({ ...q, metric: sel.metric, channel: sel.channel, productId: sel.product }), () => apis.api.kolSection(q)];
    }
    case "quyet-dinh":
      return [
        () => apis.reco.list({ queue: "all" }),
        () => apis.reco.executionStates(),
        () => apis.api.matrix(PRODUCTS_QUERY),
        ...(apis.plan ? [() => apis.plan!.get()] : []),
      ];
    case "du-lieu-shop":
      return [() => apis.api.matrix({ ...q, sort: "gmv" })];
  }
}

/** Starts the calls of these tabs for the window of `search`, kept warm; every failure is swallowed. */
export function warmTabs(tabs: readonly Tab[], apis: SellerApis, search = ""): void {
  for (const tab of tabs) {
    for (const call of tabCalls(tab, apis, search)) {
      warmCall(() => {
        try {
          void call().catch(() => undefined);
        } catch {
          // a client that throws on the spot is not waiting either
        }
      });
    }
  }
}

type IdleWindow = Window & { requestIdleCallback?: (cb: () => void) => number; cancelIdleCallback?: (id: number) => void };

function whenIdle(cb: () => void): () => void {
  const w = window as IdleWindow;
  if (typeof w.requestIdleCallback === "function") {
    const id = w.requestIdleCallback(cb);
    return () => w.cancelIdleCallback?.(id);
  }
  const t = window.setTimeout(cb, 200);
  return () => window.clearTimeout(t);
}

/**
 * Runs `start` once, when the browser is idle after the first resource has settled (the first tab is
 * on screen). Returns the cancel function.
 */
export function scheduleIdlePrefetch(start: () => void): () => void {
  let cancelIdle: (() => void) | null = null;
  let done = false;
  const off = subscribeCache((event) => {
    if (done || event.type !== "set") return;
    done = true;
    off();
    cancelIdle = whenIdle(start);
  });
  return () => {
    done = true;
    off();
    cancelIdle?.();
  };
}
