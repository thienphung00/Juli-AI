/**
 * The browser cache of the seller app (batch-8, tb4): one module-level store, no dependencies, so
 * any client module (storage, auth, API clients, hooks) can reach it without an import cycle.
 *
 * Three parts:
 *  - the resource cache: the last answer of every screen resource, keyed shop + endpoint + params
 *    (the `key` a screen gives `useResource`), shown at once on a revisit and then refreshed;
 *  - the in-flight table: identical concurrent requests share one promise;
 *  - the warm table: answers fetched ahead of time (boot, idle prefetch), taken once by the screen
 *    that asks for the same request, or dropped when the shop turns out to be another one.
 *
 * Everything is cleared on a shop switch and on logout. Nothing here computes a figure: it only
 * keeps what the API sent.
 */

/** Which version moves a resource: figures follow `data_version`, cards follow `cards_version`. */
export type ResourceKind = "figures" | "cards" | "other";

/** The endpoint tag of a screen key (`<shop>|<tag>|…`), by data kind. */
const FIGURE_TAGS: ReadonlySet<string> = new Set(["cs", "cs-products", "pt", "ptk", "pl", "sp", "products", "product-names", "plan-products"]);
const CARD_TAGS: ReadonlySet<string> = new Set(["list", "plan-count", "exec-count", "card", "th-page", "thuc-hien", "do-luong", "plan-stock"]);

export function kindOfKey(key: string): ResourceKind {
  const tag = key.split("|")[1] ?? "";
  if (FIGURE_TAGS.has(tag)) return "figures";
  if (CARD_TAGS.has(tag)) return "cards";
  return "other";
}

export type CacheEvent =
  | { readonly type: "set"; readonly key: string }
  | { readonly type: "patch"; readonly key: string }
  | { readonly type: "invalidate"; readonly kind: ResourceKind }
  | { readonly type: "clear" };

interface Entry {
  readonly data: unknown;
  readonly at: number;
}

/** The resource cache keeps the most recently used keys only. */
export const MAX_CACHED_KEYS = 200;
const entries = new Map<string, Entry>();

/** Bumps on every clear: an answer that started under an older generation is never written or delivered. */
let generation = 0;
export function cacheGeneration(): number {
  return generation;
}
const listeners = new Set<(event: CacheEvent) => void>();

function emit(event: CacheEvent): void {
  for (const listener of [...listeners]) listener(event);
}

export function subscribeCache(listener: (event: CacheEvent) => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** The last answer for this key, or undefined (a cached `undefined` is never stored). */
export function readCached<T>(key: string): { readonly data: T } | undefined {
  const entry = entries.get(key);
  if (!entry) return undefined;
  entries.delete(key); // most recently used goes last
  entries.set(key, entry);
  return { data: entry.data as T };
}

export function writeCached(key: string, data: unknown): void {
  entries.delete(key);
  entries.set(key, { data, at: Date.now() });
  while (entries.size > MAX_CACHED_KEYS) entries.delete(entries.keys().next().value as string);
  emit({ type: "set", key });
}

/** Test and diagnostics seam. */
export function cachedKeys(): readonly string[] {
  return [...entries.keys()];
}

/** Marks a kind stale: mounted resources of that kind refetch and keep showing what they have meanwhile. */
function invalidateKind(kind: ResourceKind): void {
  emit({ type: "invalidate", kind });
}

/** Everything of one shop (keys start with the shop key). */
export function clearShopCache(shopKey: string): void {
  for (const key of [...entries.keys()]) if (key.startsWith(`${shopKey}|`)) entries.delete(key);
  dropWarm(shopKey);
}

/** Shop switch or logout: nothing of the old shop may show again. */
export function clearAllCaches(): void {
  generation += 1;
  entries.clear();
  warm.clear();
  inflight.clear();
  recent.clear();
  emit({ type: "clear" });
}

// ── write responses ─────────────────────────────────────────────────────────

interface WriteResult {
  readonly id?: unknown;
  readonly status?: unknown;
  readonly versions?: unknown;
  readonly card?: unknown;
  readonly product_queue?: unknown;
}

/**
 * A card write answered (create / approve / dismiss / executed / reverted / close): when the answer
 * names a card that a cached list holds, that card takes the answer's status / versions / queue
 * place at once. Either way every card resource is invalidated and refetches behind it (the counts,
 * the execution board and a new card are not in the answer).
 */
export function applyCardWrite(result: unknown): void {
  const w = (typeof result === "object" && result !== null ? result : {}) as WriteResult;
  const id = typeof w.id === "string" ? w.id : null;
  const carries = w.status !== undefined || w.versions !== undefined;
  if (id && carries) {
    for (const [key, entry] of [...entries]) {
      if (kindOfKey(key) !== "cards") continue;
      const list = entry.data as { cards?: unknown } | null;
      if (!list || !Array.isArray(list.cards)) continue;
      const at = (list.cards as readonly { id?: unknown }[]).findIndex((c) => c?.id === id);
      if (at < 0) continue;
      const merged = { ...(list.cards[at] as object) } as Record<string, unknown>;
      if (w.status !== undefined) merged.status = w.status;
      if (w.versions !== undefined && Array.isArray(w.versions) && Array.isArray(merged.versions)) merged.versions = w.versions;
      if (w.product_queue !== undefined) merged.product_queue = w.product_queue;
      const cards = [...(list.cards as unknown[])];
      cards[at] = merged;
      entries.set(key, { data: { ...(list as object), cards }, at: Date.now() });
      emit({ type: "patch", key });
    }
  }
  // Lists that do not hold the card (a new card, the counts block, the execution board) cannot be patched,
  // and a patched list's counts moved too: the card resources refetch behind what is shown.
  dropWarmKind("cards");
  invalidateKind("cards");
}

// ── in-flight sharing ───────────────────────────────────────────────────────

const inflight = new Map<string, Promise<unknown>>();

/** Identical concurrent requests share one promise; the entry leaves when it settles. */
export function shareInflight<T>(key: string, run: () => Promise<T>): Promise<T> {
  const live = inflight.get(key);
  if (live) return live as Promise<T>;
  const p = run().finally(() => {
    if (inflight.get(key) === p) inflight.delete(key);
  });
  inflight.set(key, p);
  return p;
}

// ── warm answers (boot + idle prefetch) ─────────────────────────────────────

const WARM_TTL_MS = 60_000;
const warm = new Map<string, { readonly promise: Promise<unknown>; readonly at: number; readonly shop: string; readonly kind: ResourceKind }>();
/** When each request key last went to the network (prefetch skips what a screen just asked). */
const recent = new Map<string, number>();

let warming = 0;

/** Runs `fn` so that every request it starts is kept warm for the screen that asks next. */
export function warmCall<T>(fn: () => T): T {
  warming += 1;
  try {
    return fn();
  } finally {
    warming -= 1;
  }
}

export function isWarming(): boolean {
  return warming > 0;
}

export interface RequestId {
  /** The shop the request is for (a shop id, or the Ops path). */
  readonly shop: string;
  /** Endpoint + query, without the credentials. */
  readonly request: string;
  readonly kind?: ResourceKind;
}

/**
 * One GET through the shared layers: a warm answer is taken (once), an identical request in flight
 * is joined, and inside `warmCall` the answer is kept for the next asker. `run` does the network call.
 */
export function sharedGet<T>(id: RequestId, run: () => Promise<T>): Promise<T> {
  const key = `${id.shop}|${id.request}`;
  const asWarm = isWarming();
  if (!asWarm) {
    const hit = warm.get(key);
    if (hit) {
      warm.delete(key);
      if (Date.now() - hit.at <= WARM_TTL_MS) return (hit.promise as Promise<T>).catch(() => shareInflight(key, run));
    }
  } else {
    const seen = recent.get(key);
    const waiting = warm.get(key);
    if (waiting) return waiting.promise as Promise<T>;
    if (inflight.has(key)) return shareInflight(key, run);
    // a screen asked for this a moment ago: reading ahead would only repeat it (callers of `warmCall` ignore the result)
    if (seen !== undefined && Date.now() - seen <= WARM_TTL_MS) return Promise.reject(new Error("already read"));
  }
  recent.set(key, Date.now());
  const born = generation;
  const network = shareInflight(key, run);
  if (!asWarm) return network;
  // an answer that was on the wire during a clear is never handed to a screen afterwards
  const promise = network.then((value) => {
    if (born !== generation) throw new Error("stale: cache cleared while in flight");
    return value;
  });
  const entry = { promise, at: Date.now(), shop: id.shop, kind: id.kind ?? "other" };
  warm.set(key, entry);
  promise.catch(() => {
    if (warm.get(key) === entry) warm.delete(key);
  });
  return promise;
}

/** Warm answers of this shop are not wanted (the shop check named another shop). */
export function dropWarm(shop: string): void {
  for (const [key, w] of [...warm.entries()]) if (w.shop === shop) warm.delete(key);
}

/** The data changed on the server: warm answers of that kind are older than the data. */
export function dropWarmKind(kind: ResourceKind): void {
  for (const [key, w] of [...warm.entries()]) if (w.kind === kind) warm.delete(key);
  for (const key of [...recent.keys()]) recent.delete(key);
}

export function warmCount(): number {
  return warm.size;
}
