import { DEMO_SHOPEE_BASE } from "../shopee-analytics/client";
import { dropWarmKind, invalidateKind } from "./store";

/**
 * The light versions poll (batch-8, tb4). The server keeps two counters per shop
 * (`GET /v1/demo/shopee/versions?shop_id=` -> `{data_version, cards_version, at}`, session A's half):
 * `data_version` moves when the shop's figures change, `cards_version` when its cards change. While the
 * tab is visible (and on focus) the client asks; a moved counter refetches only the resources it
 * moves. A 404 means the server has no such route: polling stops.
 */

/** Between two polls of a visible tab (the owner's 30-60 s window). */
export const VERSIONS_POLL_MS = 45_000;

export interface Versions {
  readonly data_version: number | string;
  readonly cards_version: number | string;
  readonly at?: string;
}

export interface VersionsFetcherOptions {
  readonly token: string;
  readonly shopId: string;
  readonly fetchImpl?: typeof fetch;
  /** Reads the newest token (a refreshed session) at each poll. */
  readonly freshToken?: () => string | null;
  readonly base?: string;
}

/** One read of the versions: the answer, or null on a 404 (the server has no such route). */
export function createVersionsFetcher(options: VersionsFetcherOptions): () => Promise<Versions | null> {
  const { shopId, fetchImpl, base = DEMO_SHOPEE_BASE } = options;
  return async () => {
    const response = await (fetchImpl ?? fetch)(`${base}/versions?shop_id=${encodeURIComponent(shopId)}`, {
      method: "GET",
      headers: { Accept: "application/json", Authorization: `Bearer ${options.freshToken?.() ?? options.token}`, "X-Shop-Id": shopId },
      cache: "no-store",
    });
    if (response.status === 404) return null;
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const body = (await response.json()) as Partial<Versions> | null;
    if (!body || body.data_version === undefined || body.cards_version === undefined) throw new Error("versions: malformed");
    return { data_version: body.data_version, cards_version: body.cards_version, ...(body.at ? { at: body.at } : {}) };
  };
}

/**
 * Starts polling; returns the stop function. The first answer is the baseline (nothing refetches);
 * after it a moved `data_version` refetches the figure resources, a moved `cards_version` the card
 * resources.
 */
export function startVersionsPoll(fetchVersions: () => Promise<Versions | null>, intervalMs: number = VERSIONS_POLL_MS): () => void {
  let stopped = false;
  let busy = false;
  let last: Versions | null = null;
  const visible = () => typeof document === "undefined" || document.visibilityState !== "hidden";
  const stop = () => {
    stopped = true;
    window.clearInterval(timer);
    window.removeEventListener("focus", poll);
    document.removeEventListener("visibilitychange", onVisibility);
  };
  async function poll(): Promise<void> {
    if (stopped || busy || !visible()) return;
    busy = true;
    try {
      const now = await fetchVersions();
      if (stopped) return;
      if (now === null) {
        stop();
        return;
      }
      if (last) {
        if (String(now.data_version) !== String(last.data_version)) {
          dropWarmKind("figures");
          invalidateKind("figures");
        }
        if (String(now.cards_version) !== String(last.cards_version)) {
          dropWarmKind("cards");
          invalidateKind("cards");
        }
      }
      last = now;
    } catch {
      // a failed poll changes nothing; the next one tries again
    } finally {
      busy = false;
    }
  }
  function onVisibility() {
    if (document.visibilityState === "visible") void poll();
  }
  const timer = window.setInterval(() => void poll(), intervalMs);
  window.addEventListener("focus", poll);
  document.addEventListener("visibilitychange", onVisibility);
  void poll();
  return stop;
}
