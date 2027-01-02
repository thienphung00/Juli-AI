// The Manifest V3 service worker: wires the Connector core and the registered platform packs to
// Chrome's APIs. The registry's first pack (Shopee) runs its full runtime -- readers, daily sync,
// backfill, market search, fill jobs -- on the legacy (unprefixed) storage scope, exactly as before
// the core / platforms split. A pairing of any other platform gets the core fill-job runner on its
// own scope (T11: such a pack has form maps and a saved signal only, no readers).

import {
  MARKET_ORIGIN,
  MARKET_RUN_START_JITTER_MINUTES,
  MARKET_RUN_START_MIN_MINUTES,
  SA_KEYWORD_DATASET,
  SA_KEYWORD_RUN_START_JITTER_MINUTES,
  SA_KEYWORD_RUN_START_MIN_MINUTES,
  SA_MARKET_DATASET,
  SA_ORIGIN,
  SA_ORIGIN_PATTERN,
  SA_RUN_START_JITTER_MINUTES,
  SA_RUN_START_MIN_MINUTES,
  MAIN_PASS_JITTER_MINUTES,
  MAIN_PASS_MINUTE_GMT7,
  READER_RUN_PERIOD_MINUTES,
  type ReaderId,
  FILL_JOBS_ALARM,
  FILL_JOBS_POLL_MINUTES,
  SELLER_CENTRE_ORIGIN,
  SYNC_PERIOD_MINUTES,
  SYNC_START_JITTER_MINUTES,
} from "../platforms/shopee/config";
import { FILL_HALT_MS } from "../core/config";
import { configureClientIdentity, IngestClient, loadInstallId, type TokenInfo } from "../core/ingest/client";
import { stopDeadToken } from "../core/dead-token";
import { noteUpgradeRequired, pendingUpgrade } from "../core/min-version";
import { FillJobs as CoreFillJobs, reportDetailOf } from "../core/jobs/fill-jobs";
import { type Pairing, Pairings, pairAcross, rotateIfDue, scopedStorage } from "../core/pairings";
import type { PlatformPack } from "../platform";
import { registry } from "../platforms";
import { GatewayClient, type IngestBody } from "../platforms/shopee/ingest/client";
import type { Captured } from "../platforms/shopee/map";
import { isDataAnswer, type RequestResult } from "../platforms/shopee/runner";
import type { MarketPlan } from "../platforms/shopee/market";
import { MARKET_RUN_ALARM, MARKET_WATCHDOG_ALARM, MarketScheduler } from "../platforms/shopee/background/market";
import { registerSaContentScripts, SA_RUN_ALARM, SA_WATCHDOG_ALARM, SaMarketScheduler } from "../platforms/shopee/background/sa-market";
import type { SaPlan } from "../platforms/shopee/sa-market";
import { registerSaKeywordContentScripts, SA_KEYWORD_RUN_ALARM, SA_KEYWORD_WATCHDOG_ALARM, SaKeywordScheduler } from "../platforms/shopee/background/sa-keyword";
import type { SaKeywordPlan } from "../platforms/shopee/sa-keyword";
import { type ScAdvisorReply, ScAdvisorRelay, ScAdvisorScheduler } from "../platforms/shopee/background/advisor";
import type { ScAdvisorPlan } from "../platforms/shopee/advisor";
import { addRequests, holeRereadHold, loadState as loadShopeeState, readerRequestsLeft } from "../platforms/shopee/background/state";
import { noteNoResponse, stoppedToday } from "../core/session-stop";
import { gmt7Date } from "../core/time";
import { Connector } from "../platforms/shopee/background/connector";
import { type CatchUpLane, type DailyAlarm, LaneAlarms } from "../platforms/shopee/background/lane-alarms";
import { fillRequest, senderMatches } from "../platforms/shopee/background/fill";
import { FillJobs, readbackPages } from "../platforms/shopee/background/fill-jobs";
import { markReinjected, probeHook, reinjectSellerCentreTabs } from "../core/reinject";
import {
  nextMainAt,
  nextStockAt,
  gmt7Minute,
  READER_KICK_ALARM,
  READER_RUN_ALARM,
  READER_WATCHDOG_ALARM,
  ReaderScheduler,
  STOCK_ALARM,
} from "../platforms/shopee/background/scheduler";

const ALARM = "juli-daily-sync";
const MANIFEST_VERSION = chrome.runtime.getManifest().version;
// Every call to Juli names this version; pairing names this install (R7).
configureClientIdentity({
  version: MANIFEST_VERSION,
  installId: () => loadInstallId(chrome.storage.local),
  onUpgradeRequired: (minimum) => void noteUpgradeRequired(chrome.storage.local, MANIFEST_VERSION, minimum).catch(() => undefined),
  // batch-1124-a C3: a revoked / superseded token stops its pairing; with none left, every alarm goes.
  onTokenDead: (token, code) =>
    void stopDeadToken(
      { storage: chrome.storage.local, pairings, clearAlarms: async () => void (await chrome.alarms.clearAll()), now: () => Date.now() },
      token,
      code,
    ).catch(() => undefined),
});

const scheduler: ReaderScheduler = new ReaderScheduler({
  storage: chrome.storage.local,
  origin: SELLER_CENTRE_ORIGIN,
  version: MANIFEST_VERSION,
  now: () => Date.now(),
  tabs: {
    async open(url) {
      // A background tab: it never takes focus from the seller.
      let tab = await chrome.tabs.create({ url, active: false }).catch(() => undefined);
      // 0.3.39 (D379): Chrome running with no window open has nowhere to put a tab: a minimised window, unfocused
      if (tab?.id === undefined) {
        const win = await chrome.windows.create({ url, focused: false, state: "minimized" }).catch(() => undefined);
        tab = win?.tabs?.[0];
      }
      // Chrome must not discard the reader's tab while the page is still answering (0.3.15).
      if (tab?.id !== undefined) await chrome.tabs.update(tab.id, { autoDiscardable: false }).catch(() => undefined);
      return tab?.id;
    },
    close: (tabId) => chrome.tabs.remove(tabId),
    send: (tabId, message) => chrome.tabs.sendMessage(tabId, message),
    // 0.3.39 (D379): a page that did not answer in a background tab is shown once
    async focus(tabId) {
      await chrome.tabs.update(tabId, { active: true });
    },
    async inspect(tabId) {
      try {
        const tab = await chrome.tabs.get(tabId);
        return { open: true, url: tab.url, discarded: tab.discarded === true };
      } catch {
        return { open: false };
      }
    },
  },
  alarms: {
    create: (name, info) => chrome.alarms.create(name, info),
    clear: (name) => chrome.alarms.clear(name),
    get: (name) => chrome.alarms.get(name),
  },
  sink: {
    postReader: (job, responses) => connector.postReader(job, responses),
    reportBlock: (event) => connector.reportBlock(event),
    reportTick: (report) => connector.reportTick(report),
    readDays: (query) => connector.readDays(query),
    orderRefHasher: () => connector.orderRefHasher(),
    queueBackfillHoles: (datasets) => connector.reopenBackfillDays(datasets),
  },
  backfillBusy: async () => (await connector.backfillInFlight()) || (await market.isBusy()) || (await fillJobs.isBusy()),
  // 0.3.28 (F5.4): never two Shopee automations at once: no reader page while a fill tab is open
  fillTabOpen: () => fillJobs.tabOpen(),
  later: (ms, fn) => void setTimeout(fn, ms),
});

const gateway = new GatewayClient();

// The market search run (P92 B-10): public shopee.vn search pages, the paired shop, own alarm.
const market: MarketScheduler = new MarketScheduler({
  storage: chrome.storage.local,
  version: MANIFEST_VERSION,
  now: () => Date.now(),
  tabs: {
    async open(url) {
      const tab = await chrome.tabs.create({ url, active: false }).catch(() => undefined);
      return tab?.id;
    },
    close: (tabId) => chrome.tabs.remove(tabId),
    send: (tabId, message) => chrome.tabs.sendMessage(tabId, message),
    async inspect(tabId) {
      try {
        const tab = await chrome.tabs.get(tabId);
        return { open: true, url: tab.url };
      } catch {
        return { open: false };
      }
    },
  },
  alarms: {
    create: (name, info) => chrome.alarms.create(name, info),
    clear: (name) => chrome.alarms.clear(name),
    get: (name) => chrome.alarms.get(name),
  },
  plan: async (token) => (await gateway.marketKeywords(token)) as MarketPlan | null,
  sink: {
    postMarket: (keyword, body, capturedAt) => connector.postMarket(keyword, body, capturedAt),
    reportTick: (report) => connector.reportTick(report),
  },
  otherBusy: async () => (await scheduler.isBusy()) || (await connector.backfillInFlight()),
  later: (ms, fn) => void setTimeout(fn, ms),
});

// ETL-I4 (D601, ADR-126): the ShopeeAnalytics market run. Its own alarm and storage key; off unless
// the optional host is granted and Juli's keyword answer says `sa_enabled: true`.
const saMarket: SaMarketScheduler = new SaMarketScheduler({
  storage: chrome.storage.local,
  version: MANIFEST_VERSION,
  now: () => Date.now(),
  tabs: {
    async open(url) {
      const tab = await chrome.tabs.create({ url, active: false }).catch(() => undefined);
      return tab?.id;
    },
    close: (tabId) => chrome.tabs.remove(tabId),
    async inspect(tabId) {
      try {
        const tab = await chrome.tabs.get(tabId);
        return { open: true, url: tab.url };
      } catch {
        return { open: false };
      }
    },
  },
  alarms: {
    create: (name, info) => chrome.alarms.create(name, info),
    clear: (name) => chrome.alarms.clear(name),
    get: (name) => chrome.alarms.get(name),
  },
  plan: async (token) => (await gateway.marketKeywords(token)) as SaPlan | null,
  reportTick: (report) => connector.reportTick(report),
  granted: () => chrome.permissions.contains({ origins: [SA_ORIGIN_PATTERN] }),
  // The post is the ADR-126 contract, not an IngestBody; the client only serialises it to /v1/ingest/shopee/<dataset>.
  sink: { postSa: async (token, post) => void (await gateway.post(token, SA_MARKET_DATASET, post as unknown as IngestBody)) },
  otherBusy: async () => (await scheduler.isBusy()) || (await connector.backfillInFlight()) || (await market.isBusy()),
  later: (ms, fn) => void setTimeout(fn, ms),
});

// ETL-I4 keyword half (Q249, Q236; ADR-126): the ShopeeAnalytics keyword-page run, at most 4 pages a
// day. Its own alarm and storage key (`saKeyword`); it waits for every other tab-opening run (one tab
// at a time) and leaves them untouched. Off unless the optional SA host is granted and Juli's keyword
// answer says `sa_keyword_enabled: true`.
const saKeyword: SaKeywordScheduler = new SaKeywordScheduler({
  storage: chrome.storage.local,
  version: MANIFEST_VERSION,
  now: () => Date.now(),
  tabs: {
    async open(url) {
      const tab = await chrome.tabs.create({ url, active: false }).catch(() => undefined);
      return tab?.id;
    },
    close: (tabId) => chrome.tabs.remove(tabId),
    async inspect(tabId) {
      try {
        const tab = await chrome.tabs.get(tabId);
        return { open: true, url: tab.url };
      } catch {
        return { open: false };
      }
    },
  },
  alarms: {
    create: (name, info) => chrome.alarms.create(name, info),
    clear: (name) => chrome.alarms.clear(name),
    get: (name) => chrome.alarms.get(name),
  },
  plan: async (token) => (await gateway.marketKeywords(token)) as SaKeywordPlan | null,
  reportTick: (report) => connector.reportTick(report),
  granted: () => chrome.permissions.contains({ origins: [SA_ORIGIN_PATTERN] }),
  // The post is the keyword contract, not an IngestBody; the client only serialises it to /v1/ingest/shopee/<dataset>.
  sink: { postSaKeyword: async (token, post) => void (await gateway.post(token, SA_KEYWORD_DATASET, post as unknown as IngestBody)) },
  otherBusy: async () =>
    (await scheduler.isBusy()) || (await connector.backfillInFlight()) || (await market.isBusy()) || (await saMarket.isBusy()),
  later: (ms, fn) => void setTimeout(fn, ms),
});

// SCA-C1 (0.3.53): the Quân Sư Bán Hàng reads (Top Từ Khóa weekly, Cạnh Tranh for the server's due own products, at most
// 10 a day). On the market run's daily alarm (no beat of its own) and when a Phân tích bán hàng tab proves its session;
// each GET goes out from that tab's page hook like a backfill day. No such tab: a quiet skip until the next one.
const advisorRelay = new ScAdvisorRelay({
  async sellerCentreTabs() {
    const tabs = await chrome.tabs.query({ url: `${SELLER_CENTRE_ORIGIN}/datacenter/*` });
    const held = new Set([...(await scheduler.activeTabIds()), ...(await market.activeTabIds())]);
    return tabs.map((t) => t.id).filter((id): id is number => typeof id === "number" && !held.has(id));
  },
  send: (tabId, message) => chrome.tabs.sendMessage(tabId, message),
  charge: () => addRequests(chrome.storage.local, gmt7Date(Math.floor(Date.now() / 1000)), 1, "advisor"),
  // 0.3.55: a call with no HTTP response is free; the second one stops the advisor for the VN day and tells Juli
  noResponse: async () => {
    const verdict = await noteNoResponse(chrome.storage.local, "advisor", gmt7Date(Math.floor(Date.now() / 1000)), new Date().toISOString());
    if (verdict === "stopped") await connector.reportSessionDead("advisor");
  },
  later: (ms, fn) => void setTimeout(fn, ms),
  newId: () => crypto.randomUUID(),
});
const advisor: ScAdvisorScheduler = new ScAdvisorScheduler({
  storage: chrome.storage.local,
  version: MANIFEST_VERSION,
  now: () => Date.now(),
  plan: async (token) => (await gateway.marketKeywords(token)) as ScAdvisorPlan | null,
  call: (endpoint, params) => advisorRelay.call(endpoint, params),
  // The post is the SCA-B1 contract (flat rows, period = the VN read day); the client sends it to /v1/ingest/shopee/<dataset>.
  sink: {
    post: async (token, dataset, body) => void (await gateway.post(token, dataset, body)),
    // C6 (verify F1): POST /v1/ingest/status, the server's report_drift (sc_read_log drift row, the dataset's drift flag)
    reportDrift: async (token, dataset, endpoint, drift) => void (await gateway.reportDrift(token, dataset, MANIFEST_VERSION, endpoint, drift)),
    reportTick: (report) => connector.reportTick(report),
  },
  // verify F5: no Seller Centre call without room in the shop's daily budget for reads
  budgetLeft: async () => {
    const state = await loadShopeeState(chrome.storage.local);
    const day = gmt7Date(Math.floor(Date.now() / 1000));
    return Math.max(0, readerRequestsLeft(state, day) - holeRereadHold(state, day)); // 0.3.55: the hole-day re-read's reserve stays
  },
  stopped: (day) => stoppedToday(chrome.storage.local, "advisor", day),
  // one Shopee automation at a time: the Seller Centre readers, the backfill and the market run (verify F7)
  otherBusy: async () => (await scheduler.isBusy()) || (await connector.backfillInFlight()) || (await market.isBusy()),
  pause: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
});

function registerSaScripts(): Promise<unknown> {
  const deps = {
    contains: (origins: string[]) => chrome.permissions.contains({ origins }),
    registeredIds: async (ids: string[]) => (await chrome.scripting.getRegisteredContentScripts({ ids })).map((s) => s.id),
    register: (scripts: chrome.scripting.RegisteredContentScript[]) => chrome.scripting.registerContentScripts(scripts),
  };
  // not granted yet / already registered: the next start or grant tries again
  return Promise.all([registerSaContentScripts(deps).catch(() => undefined), registerSaKeywordContentScripts(deps).catch(() => undefined)]);
}

const connector: Connector = new Connector({
  storage: chrome.storage.local,
  client: gateway,
  version: MANIFEST_VERSION,
  now: () => Date.now(),
  busy: async () => (await scheduler.isBusy()) || (await market.isBusy()),
  tabs: {
    async sellerCentreTabs() {
      // 0.3.29: the sync and the backfill replay /api/mydata/*, which only Phân tích bán hàng tabs answer
      const tabs = await chrome.tabs.query({ url: `${SELLER_CENTRE_ORIGIN}/datacenter/*` });
      // Never the scheduler's own background tab: the daily sync and the backfill talk to the
      // seller's tabs only.
      const held = new Set([...(await scheduler.activeTabIds()), ...(await market.activeTabIds())]);
      return tabs.map((t) => t.id).filter((id): id is number => typeof id === "number" && !held.has(id));
    },
    send: (tabId, message) => chrome.tabs.sendMessage(tabId, message),
  },
});

// Fill jobs (P97 D85.6): approved cards queued by Juli, one page at a time, ordinary pace.
const fillJobs = new FillJobs({
  storage: chrome.storage.local,
  client: gateway,
  now: () => Date.now(),
  tabs: {
    async openPage(url) {
      const tab = await chrome.tabs.create({ url, active: false }).catch(() => undefined);
      return tab?.id;
    },
    async inspect(tabId) {
      try {
        const tab = await chrome.tabs.get(tabId);
        return { open: true, url: tab.url };
      } catch {
        return { open: false };
      }
    },
    close: async (tabId) => {
      await chrome.tabs.remove(tabId).catch(() => undefined);
    },
  },
  // contract C: list read-backs go to the readers (their own background tab, the usual ingest path)
  readback: {
    pages: readbackPages,
    start: (pages) => scheduler.readNow(pages as ReaderId[]).then(() => void scheduler.tick({ trigger: "kick" })),
    readSince: (pages, since) => scheduler.readSince(pages as ReaderId[], since),
  },
  heartbeat: {
    sellerCentreOpen: async () => (await chrome.tabs.query({ url: `${SELLER_CENTRE_ORIGIN}/*` })).length > 0,
    // "Đối chiếu ngay" from the Juli app: the same run as the popup's sync button.
    reconcile: async () => {
      await Promise.all([scheduler.clearBlock(), market.clearBlock()]);
      await connector.syncNow();
      void scheduler.tick({ manual: true });
    },
  },
  busy: async () => (await scheduler.isBusy()) || (await market.isBusy()) || (await connector.backfillInFlight()),
  halt: (reason, page, detail) => scheduler.haltFor(reason, page, detail),
});

// -- pairings of the other platforms (T11) ---------------------------------------------------

/** The first path segment of a Seller Centre tab's URL ("datacenter", "portal"), or undefined. */
function sectionOfTabUrl(url: string | undefined): string | undefined {
  try {
    return new URL(url ?? "").pathname.split("/")[1] || undefined;
  } catch {
    return undefined;
  }
}

const pairings = new Pairings(chrome.storage.local, registry.legacy.id);
const otherRunners = new Map<string, CoreFillJobs>();

/** A pairing outside the legacy scope and its pack (none while no such pack is registered). */
async function otherPairings(): Promise<{ pairing: Pairing; pack: PlatformPack }[]> {
  const live = await pairings.list().catch(() => []);
  return live
    .filter((p) => p.scope !== "")
    .map((pairing) => ({ pairing, pack: registry.get(pairing.platform) }))
    .filter((x): x is { pairing: Pairing; pack: PlatformPack } => x.pack !== undefined);
}

/** The fill-job runner of one other-platform pairing: its own scope, client and pack. */
function runnerFor(pairing: Pairing, pack: PlatformPack): CoreFillJobs {
  const key = `${pairing.shopId}|${pairing.platform}`;
  const known = otherRunners.get(key);
  if (known) return known;
  const storage = scopedStorage(chrome.storage.local, pairing.scope);
  const runner = new CoreFillJobs({
    storage,
    client: new IngestClient(pack.id),
    pack,
    now: () => Date.now(),
    tabs: {
      async openPage(url) {
        const tab = await chrome.tabs.create({ url, active: false }).catch(() => undefined);
        return tab?.id;
      },
      async inspect(tabId) {
        try {
          const tab = await chrome.tabs.get(tabId);
          return { open: true, url: tab.url };
        } catch {
          return { open: false };
        }
      },
    },
    // One job page open at a time across every pairing.
    busy: async () => await fillJobs.isBusy(),
    halt: async (reason, page) => {
      const now = Date.now();
      await storage.set({ readers: { blocked: { at: new Date(now).toISOString(), reason, page, until: now + FILL_HALT_MS } } });
    },
  });
  otherRunners.set(key, runner);
  return runner;
}

async function pollOtherPairings(): Promise<void> {
  for (const { pairing, pack } of await otherPairings()) await runnerFor(pairing, pack).poll().catch(() => undefined);
}

async function rotateOtherPairings(): Promise<void> {
  for (const { pairing, pack } of await otherPairings()) {
    await rotateIfDue(scopedStorage(chrome.storage.local, pairing.scope), new IngestClient(pack.id), Date.now()).catch(() => undefined);
  }
}

/** The other-platform pairing whose pack owns this tab's page, if any. */
async function otherPairingForTab(url: string | undefined): Promise<{ pairing: Pairing; pack: PlatformPack } | undefined> {
  if (!url) return undefined;
  const pack = registry.forUrl(url);
  if (!pack || pack === registry.legacy) return undefined;
  return (await otherPairings()).find((x) => x.pack === pack);
}

/** A pairing code goes to each platform in turn (the legacy pack first, as before). */
async function pair(code: string): Promise<TokenInfo & { optionalHosts?: string[] }> {
  const { pack, token } = await pairAcross(registry.packs, async (pack) =>
    pack === registry.legacy ? connector.pair(code) : new IngestClient(pack.id).pair(code.trim(), `Juli Connector ${MANIFEST_VERSION}`),
  );
  // C3: a stopped install (its token died, every alarm cleared) runs again from this pairing.
  await ensureAlarms().catch(() => undefined);
  if (pack === registry.legacy) {
    await pairings.record(token, pack.id);
    await connector.backfillStep();
    // 0.3.19: pairing starts the reader schedule (a minute later) instead of waiting for tomorrow.
    await scheduler.requestKick("pair");
    return token;
  }
  await pairings.record(token, pack.id, true);
  return { ...token, optionalHosts: [...pack.optionalHosts] };
}

// A pack whose site is an optional host gets its content script registered once the seller grants
// the host (a manifest content script cannot match an ungranted optional host).
const OTHER_CONTENT_SCRIPTS: Record<string, string> = { tiktok: "tiktokcontent.js" };

async function registerOptionalContentScripts(): Promise<void> {
  for (const pack of registry.packs) {
    const file = OTHER_CONTENT_SCRIPTS[pack.id];
    if (!file || pack.optionalHosts.length === 0) continue;
    const id = `juli-${pack.id}`;
    try {
      if (!(await chrome.permissions.contains({ origins: [...pack.optionalHosts] }))) continue;
      if ((await chrome.scripting.getRegisteredContentScripts({ ids: [id] })).length > 0) continue;
      await chrome.scripting.registerContentScripts([{ id, matches: [...pack.optionalHosts], js: [file], runAt: "document_idle", persistAcrossSessions: true }]);
    } catch {
      // not granted yet, or already registered: the next start / grant tries again
    }
  }
}
chrome.permissions.onAdded.addListener(() => {
  void registerOptionalContentScripts();
  void registerSaScripts();
});

async function ensureFillAlarm(): Promise<void> {
  if (await chrome.alarms.get(FILL_JOBS_ALARM)) return;
  await chrome.alarms.create(FILL_JOBS_ALARM, { delayInMinutes: 1, periodInMinutes: FILL_JOBS_POLL_MINUTES });
}

// 0.3.56 (t2-alarms, row i): the daily lanes' alarms keep their stored place when an update clears them
const laneAlarms = new LaneAlarms({
  storage: chrome.storage.local,
  alarms: { get: (name) => chrome.alarms.get(name), create: (name, info) => chrome.alarms.create(name, info) },
  now: () => Date.now(),
});
const SYNC_DAILY: DailyAlarm = { name: ALARM, startMinutes: 30, jitterMinutes: SYNC_START_JITTER_MINUTES, periodMinutes: SYNC_PERIOD_MINUTES };
const MARKET_DAILY: DailyAlarm = {
  name: MARKET_RUN_ALARM,
  startMinutes: MARKET_RUN_START_MIN_MINUTES,
  jitterMinutes: MARKET_RUN_START_JITTER_MINUTES,
  periodMinutes: READER_RUN_PERIOD_MINUTES,
};
const SA_DAILY: DailyAlarm = {
  name: SA_RUN_ALARM,
  startMinutes: SA_RUN_START_MIN_MINUTES,
  jitterMinutes: SA_RUN_START_JITTER_MINUTES,
  periodMinutes: READER_RUN_PERIOD_MINUTES,
};
const SA_KEYWORD_DAILY: DailyAlarm = {
  name: SA_KEYWORD_RUN_ALARM,
  startMinutes: SA_KEYWORD_RUN_START_MIN_MINUTES,
  jitterMinutes: SA_KEYWORD_RUN_START_JITTER_MINUTES,
  periodMinutes: READER_RUN_PERIOD_MINUTES,
};

async function ensureAlarm(): Promise<void> {
  await laneAlarms.ensure(SYNC_DAILY);
}

/** The daily-sync alarm's work (also the start catch-up's when yesterday was never asked for). */
async function dailySyncWork(): Promise<void> {
  await connector.rotateIfDue();
  await rotateOtherPairings();
  await connector.flushQueue();
  await connector.dailySync();
  await connector.backfillStep();
}

/** The market alarm's work: the market run, and the advisor that rides its alarm. */
async function marketWork(): Promise<void> {
  await market.tick();
  await advisor.tick();
}

/** 0.3.56 (row i): every alarm-driven lane without a catch-up of its own (the readers and stock have scheduler.due()). */
const CATCH_UP_LANES: readonly CatchUpLane[] = [
  { name: "daily_sync", alarm: SYNC_DAILY, done: () => connector.syncDoneToday(), due: () => connector.syncDue(), run: dailySyncWork },
  { name: "market", alarm: MARKET_DAILY, done: () => market.doneToday(), due: () => market.due(), run: marketWork },
  { name: "sa_market", alarm: SA_DAILY, done: () => saMarket.doneToday(), due: () => saMarket.due(), run: () => saMarket.tick() },
  { name: "sa_keyword", alarm: SA_KEYWORD_DAILY, done: () => saKeyword.doneToday(), due: () => saKeyword.due(), run: () => saKeyword.tick() },
];

/** 0.3.56 (GAP-update-loses-run-watchdog): every lane's run gets its watchdog back (or ends) on a start and a heartbeat. */
async function healLanes(): Promise<void> {
  await scheduler.heal().catch(() => undefined);
  await market.heal().catch(() => undefined);
  await saMarket.heal().catch(() => undefined);
  await saKeyword.heal().catch(() => undefined);
}

/** C3: only while a pairing holds a live token; the lanes' own gates decide the rest. */
async function catchUpLanes(): Promise<void> {
  if ((await pairings.list().catch(() => [])).length === 0) return;
  await laneAlarms.catchUp(CATCH_UP_LANES);
}

// The tab-opening schedule has its own daily alarm (random start) and a one-minute watchdog
// that exists only while a run is in progress.
async function ensureReaderAlarm(): Promise<void> {
  // an alarm left by an older version (a random minute of the day) is replaced by the 06:35 window
  const existing = await chrome.alarms.get(READER_RUN_ALARM);
  if (existing && gmt7Minute(existing.scheduledTime) >= MAIN_PASS_MINUTE_GMT7 && gmt7Minute(existing.scheduledTime) <= MAIN_PASS_MINUTE_GMT7 + MAIN_PASS_JITTER_MINUTES) return;
  // 0.3.38 (contract 9): the main pass starts at 06:35 GMT+7 plus up to 25 minutes (no longer a random install-time minute)
  await chrome.alarms.create(READER_RUN_ALARM, {
    when: nextMainAt(Date.now(), Math.random()),
    periodInMinutes: READER_RUN_PERIOD_MINUTES,
  });
}

async function ensureSaAlarm(): Promise<void> {
  await laneAlarms.ensure(SA_DAILY);
}

async function ensureSaKeywordAlarm(): Promise<void> {
  await laneAlarms.ensure(SA_KEYWORD_DAILY);
}

async function ensureMarketAlarm(): Promise<void> {
  await laneAlarms.ensure(MARKET_DAILY);
}

// 0.3.19: the fixed 06:30 GMT+7 stock read (the product list only). A missed time (Chrome closed)
// is caught by `boot` below at the next start.
async function ensureStockAlarm(): Promise<void> {
  if (await chrome.alarms.get(STOCK_ALARM)) return;
  await chrome.alarms.create(STOCK_ALARM, { when: nextStockAt(Date.now()), periodInMinutes: 24 * 60 });
}

async function ensureAlarms(): Promise<void> {
  await ensureAlarm();
  await ensureReaderAlarm();
  await ensureMarketAlarm();
  await ensureSaAlarm();
  await ensureSaKeywordAlarm();
  await ensureFillAlarm();
  await ensureStockAlarm();
}

/**
 * Every service-worker start (0.3.19): the alarms exist (not only after install / Chrome start),
 * and when today's run or today's stock read is still due, a start is queued a minute later.
 */
/** C3: the alarms exist only while a pairing holds a live token (a dead token's install stays stopped). */
async function ensureAlarmsIfPaired(): Promise<void> {
  if ((await pairings.list()).length === 0) return;
  await ensureAlarms();
}

async function boot(reason: string): Promise<void> {
  await ensureAlarmsIfPaired().catch(() => undefined);
  await registerOptionalContentScripts();
  await registerSaScripts();
  // batch 8 (0.3.40, A5): a run that lost its watchdog (alarms are cleared on a browser restart or an
  // update), an expired run, or a stall past READER_STALL_MS is healed before anything else; 0.3.56: every lane's
  await healLanes();
  // 0.3.56 (row i): the lanes whose daily alarm an update cleared run now when due (their own gates decide)
  await catchUpLanes().catch(() => undefined);
  if (await chrome.alarms.get(READER_KICK_ALARM)) return;
  if (await scheduler.due()) await scheduler.requestKick(reason);
}

/** After an update / reinstall: the relay (and, where none is left, the hook) into open Seller Centre tabs. */
function reinject(): Promise<number> {
  return reinjectSellerCentreTabs({
    sellerCentreTabs: () => chrome.tabs.query({ url: `${SELLER_CENTRE_ORIGIN}/*` }),
    probe: async (tabId) => (await chrome.scripting.executeScript({ target: { tabId }, world: "MAIN", func: probeHook }))[0]?.result,
    injectHook: async (tabId) => {
      await chrome.scripting.executeScript({ target: { tabId }, world: "MAIN", files: ["hook.js"] });
    },
    injectRelay: async (tabId) => {
      await chrome.scripting.executeScript({ target: { tabId }, func: markReinjected });
      await chrome.scripting.executeScript({ target: { tabId }, files: ["content.js"] });
    },
  });
}

chrome.runtime.onInstalled.addListener((details) => {
  void (async () => {
    await ensureAlarmsIfPaired().catch(() => undefined);
    if (details.reason === "install" || details.reason === "update") await reinject().catch(() => 0);
    await boot(details.reason === "update" ? "update" : "install");
  })();
});
chrome.runtime.onStartup.addListener(() => void boot("chrome_start"));
void boot("worker_start");

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === FILL_JOBS_ALARM) {
    void fillJobs.poll();
    void pollOtherPairings();
    // batch 8 (0.3.40, A5): the heartbeat poll also keeps the run loop alive (the daily alarm, the watchdog, a stall)
    void (async () => {
      await ensureAlarmsIfPaired().catch(() => undefined);
      await healLanes();
      await catchUpLanes().catch(() => undefined);
    })();
    return;
  }
  if (alarm.name === MARKET_RUN_ALARM || alarm.name === MARKET_WATCHDOG_ALARM) {
    void market.tick();
    if (alarm.name === MARKET_RUN_ALARM) void advisor.tick();
    return;
  }
  if (alarm.name === SA_RUN_ALARM || alarm.name === SA_WATCHDOG_ALARM) {
    void saMarket.tick();
    return;
  }
  if (alarm.name === SA_KEYWORD_RUN_ALARM || alarm.name === SA_KEYWORD_WATCHDOG_ALARM) {
    void saKeyword.tick();
    return;
  }
  if (alarm.name === READER_RUN_ALARM || alarm.name === READER_WATCHDOG_ALARM) {
    void (async () => {
      if (alarm.name === READER_RUN_ALARM) await connector.flushQueue();
      await scheduler.tick(alarm.name === READER_RUN_ALARM ? { trigger: "daily_alarm" } : {});
    })();
    return;
  }
  if (alarm.name === READER_KICK_ALARM || alarm.name === STOCK_ALARM) {
    void (async () => {
      await connector.flushQueue();
      await scheduler.tick({ trigger: alarm.name === STOCK_ALARM ? "stock_alarm" : "kick" });
    })();
    return;
  }
  if (alarm.name !== ALARM) return;
  void dailySyncWork();
});

// 0.3.28 (F5.3): a reader or fill tab that lands on Shopee's traffic-check page mid-run stops at once
chrome.tabs.onUpdated?.addListener((tabId, changeInfo) => {
  if (!changeInfo.url) return;
  void scheduler.onTabUrl(tabId, changeInfo.url).catch(() => undefined);
  void fillJobs.onTabUrl(tabId, changeInfo.url).catch(() => undefined);
});

chrome.tabs.onRemoved.addListener((tabId) => {
  void scheduler.onTabRemoved(tabId);
  void market.onTabRemoved(tabId);
  void saMarket.onTabRemoved(tabId);
  void saKeyword.onTabRemoved(tabId);
});

function progressOf(raw: unknown): { filled: number; total: number } | undefined {
  const p = raw as { filled?: unknown; total?: unknown } | null;
  if (!p || !Number.isInteger(p.filled) || !Number.isInteger(p.total)) return undefined;
  const filled = p.filled as number;
  const total = p.total as number;
  return filled >= 0 && total >= 1 && total <= 999 && filled <= total ? { filled, total } : undefined;
}

function fromSellerCentreTab(sender: chrome.runtime.MessageSender): boolean {
  return sender.id === chrome.runtime.id && !!sender.tab?.url?.startsWith(`${SELLER_CENTRE_ORIGIN}/`);
}

function fromMarketTab(sender: chrome.runtime.MessageSender): boolean {
  return sender.id === chrome.runtime.id && !!sender.tab?.url?.startsWith(`${MARKET_ORIGIN}/`);
}

function fromSaTab(sender: chrome.runtime.MessageSender): boolean {
  return sender.id === chrome.runtime.id && !!sender.tab?.url?.startsWith(`${SA_ORIGIN}/`);
}

function fromExtensionPage(sender: chrome.runtime.MessageSender): boolean {
  return sender.id === chrome.runtime.id && !sender.tab;
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  const msg = message as { type?: string } & Record<string, unknown>;
  const respond = (work: Promise<unknown>) => {
    work.then(
      (value) => sendResponse({ ok: true, value }),
      (error: unknown) => sendResponse({ ok: false, error: String((error as Error)?.message ?? error) }),
    );
    return true;
  };

  // After each of these, the backfill takes its next step (it is a no-op when
  // done, stopped, waiting for an answer or without a Seller Centre tab).
  const thenBackfill = <T>(work: Promise<T>) =>
    work.then(async (value) => {
      await connector.backfillStep();
      return value;
    });

  if (fromMarketTab(sender)) {
    // Only the search tab the market run opened is listened to; any other tab is ignored.
    const tabId = sender.tab?.id;
    if (tabId === undefined) return undefined;
    if (msg.type === "market-result") {
      return respond(market.onResult(tabId, msg as { keyword?: unknown; status?: unknown; body?: unknown; capturedAt?: unknown }).then(() => market.tick()));
    }
    if (msg.type === "market-tab-ready") return respond(market.onTabReady(tabId, sender.tab?.url));
    if (msg.type === "market-blocked") return respond(market.onBlocked(tabId, String(msg.reason ?? "")).then(() => market.tick()));
    return undefined;
  }
  if (fromSaTab(sender)) {
    // Only the market tool tab the SA run opened is listened to; any other tab is ignored.
    const tabId = sender.tab?.id;
    if (tabId === undefined) return undefined;
    // the keyword page's relay (ETL-I4 keyword half): only the tab the keyword run opened counts
    if (msg.type === "sa-keyword-result") {
      return respond(saKeyword.onResult(tabId, msg as { keyword?: unknown; wall?: unknown; card?: unknown; capturedAt?: unknown }).then(() => saKeyword.tick()));
    }
    if (msg.type === "sa-keyword-tab-ready") return respond(saKeyword.onTabReady(tabId, sender.tab?.url));
    if (msg.type === "sa-market-result") {
      return respond(saMarket.onResult(tabId, msg as { keyword?: unknown; status?: unknown; body?: unknown; capturedAt?: unknown }).then(() => saMarket.tick()));
    }
    if (msg.type === "sa-market-tab-ready") return respond(saMarket.onTabReady(tabId, sender.tab?.url));
    if (msg.type === "sa-market-blocked") return respond(saMarket.onBlocked(tabId, String(msg.reason ?? "")).then(() => saMarket.tick()));
    return undefined;
  }
  if (sender.id === chrome.runtime.id && sender.tab && !fromSellerCentreTab(sender) && !fromMarketTab(sender)) {
    // A page of another platform's pack: only its pairing's fill jobs are served there.
    const url = sender.tab.url;
    if (msg.type === "fill-job-request" || msg.type === "fill-job-report" || msg.type === "fill-job-halt") {
      return respond(
        otherPairingForTab(url).then(async (found) => {
          if (!found) return msg.type === "fill-job-request" ? { ok: false, reason: "inactive" } : "ignored";
          const runner = runnerFor(found.pairing, found.pack);
          if (msg.type === "fill-job-request") return runner.jobFor(url, String(msg.jobId ?? ""));
          if (msg.type === "fill-job-halt") return runner.halt(String(msg.jobId ?? ""), new URL(url ?? found.pack.origin).pathname);
          const status = String(msg.status ?? "");
          if (!["opened", "filled", "saved", "captured", "failed"].includes(status)) return "ignored";
          const ref = typeof msg.capturedRef === "string" && /^\d{1,20}$/.test(msg.capturedRef) ? msg.capturedRef : undefined;
          return runner.report(String(msg.jobId ?? ""), status as "opened" | "filled" | "saved" | "captured" | "failed", {
            ...(ref ? { capturedRef: ref } : {}),
            ...(typeof msg.error === "string" ? { error: msg.error } : {}),
            ...(progressOf(msg.progress) ? { progress: progressOf(msg.progress)! } : {}),
            ...(reportDetailOf(msg.detail) ? { detail: reportDetailOf(msg.detail)! } : {}),
          });
        }),
      );
    }
    return undefined;
  }
  if (fromSellerCentreTab(sender)) {
    const tabId = sender.tab?.id;
    if (msg.type === "reader-result" && tabId !== undefined) {
      return respond(scheduler.onResult(tabId, msg as { job?: unknown; status?: unknown; responses?: unknown }).then(() => scheduler.tick()));
    }
    if (msg.type === "reader-waiting" && tabId !== undefined) {
      // R0-password-modal-wait (Q169): the page waits on the seller's password confirmation
      return respond(scheduler.onWaiting(tabId, msg as { reason?: unknown }));
    }
    if (msg.type === "tab-ready" && tabId !== undefined) {
      // The scheduler's own background tab belongs to the scheduler, not to the sync / backfill.
      return respond(
        scheduler.onTabReady(tabId, sender.tab?.url).then((own) => (own ? "reader" : thenBackfill(connector.tabReady()))),
      );
    }
    if (msg.type === "capture") {
      // A data answer proves the seller's session: a login block on the readers is over.
      return respond(
        thenBackfill(connector.pageCapture(msg as unknown as Captured)).then(async (outcome) => {
          // The tab's Seller Centre section ("datacenter" = Phân tích bán hàng): a call that answered
          // there means its password dialog is confirmed, so the pages it blocked are read again.
          if (isDataAnswer(200, (msg as unknown as Captured).body)) {
            await scheduler.sessionSeen(sectionOfTabUrl(sender.tab?.url));
            // SCA-C1: a Phân tích bán hàng tab with a live session can send today's advisor reads (once a day)
            if (sectionOfTabUrl(sender.tab?.url) === "datacenter") void advisor.tick();
          }
          return outcome;
        }),
      );
    }
    if (msg.type === "fill-request") {
      // Listing fill-in (p91 D-13): only the edit page that carries this card's code asks.
      const code = String(msg.code ?? "");
      const itemId = String(msg.itemId ?? "");
      if (!senderMatches(sender.tab?.url, code, itemId)) return respond(Promise.resolve({ ok: false, reason: "inactive" }));
      return respond(fillRequest({ storage: chrome.storage.local, client: gateway }, code, itemId));
    }
    if (msg.type === "fill-job-request") {
      return respond(fillJobs.jobFor(sender.tab?.url, String(msg.jobId ?? "")));
    }
    if (msg.type === "fill-job-report") {
      const status = String(msg.status ?? "");
      if (!["opened", "filled", "saved", "captured", "failed"].includes(status)) return respond(Promise.resolve("ignored"));
      const ref = typeof msg.capturedRef === "string" && /^\d{1,20}$/.test(msg.capturedRef) ? msg.capturedRef : undefined;
      return respond(
        fillJobs.report(String(msg.jobId ?? ""), status as "opened" | "filled" | "saved" | "captured" | "failed", {
          ...(ref ? { capturedRef: ref } : {}),
          ...(typeof msg.error === "string" ? { error: msg.error } : {}),
          ...(progressOf(msg.progress) ? { progress: progressOf(msg.progress)! } : {}),
          ...(reportDetailOf(msg.detail) ? { detail: reportDetailOf(msg.detail)! } : {}),
        }),
      );
    }
    if (msg.type === "fill-job-halt") {
      return respond(fillJobs.halt(String(msg.jobId ?? ""), new URL(sender.tab?.url ?? SELLER_CENTRE_ORIGIN).pathname));
    }
    if (msg.type === "current-values") {
      // contract D: the rows a fill / read-back page showed (validated again in postCurrent)
      return respond(connector.postCurrent(msg.rows));
    }
    if (msg.type === "sync-result") return respond(connector.syncResult(String(msg.status), Number(msg.sent) || 0, Number(msg.failed) || 0));
    if (msg.type === "advisor-result") return respond(Promise.resolve(advisorRelay.onResult(msg as ScAdvisorReply)));
    if (msg.type === "backfill-result") {
      const results = Array.isArray(msg.results) ? (msg.results as RequestResult[]) : [];
      return respond(thenBackfill(connector.backfillResult(String(msg.day), String(msg.status), results)));
    }
    return undefined;
  }
  if (fromExtensionPage(sender)) {
    if (msg.type === "pair") return respond(pair(String(msg.code ?? "")));
    if (msg.type === "unpair") {
      // The popup's pairing (the legacy pack's); its index entry goes with it.
      return respond(
        connector.state().then(async (state) => {
          await connector.unpair();
          if (state.token?.shop_id) await pairings.remove(state.token.shop_id);
        }),
      );
    }
    if (msg.type === "state") {
      return respond(
        Promise.all([connector.state(), pendingUpgrade(chrome.storage.local, MANIFEST_VERSION).catch(() => null)]).then(([state, upgrade]) => ({
          ...state,
          upgradeRequired: upgrade,
        })),
      );
    }
    // The optional hosts of the other platforms' pairings: the popup asks for them with a button.
    if (msg.type === "optional-hosts") {
      return respond(otherPairings().then((list) => [...new Set(list.flatMap((x) => [...x.pack.optionalHosts]))]));
    }
    if (msg.type === "server-status") return respond(connector.serverStatus());
    if (msg.type === "show-waiting-tab") return respond(scheduler.showWaitingTab());
    if (msg.type === "sync-now") {
      return respond(
        Promise.all([scheduler.clearBlock(), market.clearBlock(), saMarket.clearBlock(), saKeyword.clearBlock()]).then(async () => {
          const result = await thenBackfill(connector.syncNow());
          void scheduler.tick({ manual: true });
          void market.tick();
          void saMarket.tick();
          void saKeyword.tick();
          return result;
        }),
      );
    }
  }
  return undefined;
});
