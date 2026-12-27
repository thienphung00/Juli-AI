// @vitest-environment jsdom
// Connector 0.3.55: a sync replay with no HTTP response travels page hook -> content relay -> service worker as `failed`
// and is not charged. The REAL content script is loaded (fake chrome.runtime); the hook's own counting is the pure
// `tallyReplay` (page/hook.ts is page code); the service worker's line is
// `connector.syncResult(String(msg.status), Number(msg.sent) || 0, Number(msg.failed) || 0)` (background/sw.ts).
import { beforeAll, describe, expect, it, vi } from "vitest";
import { CHANNEL, SELLER_CENTRE_ORIGIN } from "../src/platforms/shopee/config";
import { Connector } from "../src/platforms/shopee/background/connector";
import { GatewayClient, type TokenInfo } from "../src/platforms/shopee/ingest/client";
import { tallyReplay } from "../src/platforms/shopee/sync";

const sentToWorker: Record<string, unknown>[] = [];

beforeAll(async () => {
  (globalThis as unknown as { chrome: unknown }).chrome = {
    runtime: {
      sendMessage: vi.fn(async (message: Record<string, unknown>) => {
        sentToWorker.push(message);
        return undefined;
      }),
      onMessage: { addListener: vi.fn() },
    },
  };
  await import("../src/platforms/shopee/content/content");
});

/** What the page hook posts after a sync plan whose replays got `responses` (undefined = the fetch threw). */
function hookReply(responses: (object | undefined)[]) {
  let tally = { sent: 0, failed: 0 };
  for (const response of responses) tally = tallyReplay(tally, response !== undefined);
  return { channel: CHANNEL, kind: "sync-result", status: "done", ...tally };
}

function post(data: object) {
  window.dispatchEvent(new MessageEvent("message", { data, origin: SELLER_CENTRE_ORIGIN, source: window }));
}

const TOKEN: TokenInfo = { token: "jci_x", token_id: "t1", shop_id: "s1", platform: "shopee", expires_at: "2027-01-10T00:00:00Z", rotate_after: "2027-01-05T00:00:00Z" };

class MemoryStorage {
  data: Record<string, unknown> = {};
  async get(keys?: string | string[] | null) {
    const list = keys == null ? Object.keys(this.data) : Array.isArray(keys) ? keys : [keys];
    return Object.fromEntries(list.filter((k) => this.data[k] != null).map((k) => [k, this.data[k]]));
  }
  async set(items: Record<string, unknown>) {
    Object.assign(this.data, JSON.parse(JSON.stringify(items)));
  }
}

describe("the sync result's `failed` reaches the service worker and is not charged", () => {
  it("relays sent and failed, and a sync whose replays all failed leaves the budget unchanged", async () => {
    sentToWorker.length = 0;
    post(hookReply([undefined, undefined, undefined, undefined]));
    const relayed = sentToWorker.find((m) => m.type === "sync-result");
    expect(relayed).toEqual({ type: "sync-result", status: "done", sent: 0, failed: 4 });

    const storage = new MemoryStorage();
    storage.data.token = TOKEN;
    const connector = new Connector({
      storage,
      client: new GatewayClient(async () => new Response("{}")),
      tabs: { sellerCentreTabs: async () => [7], send: async () => undefined },
      version: "0.3.55",
      now: () => Date.UTC(2026, 11, 27, 3, 0, 0),
    } as never);
    const msg = relayed as { status: unknown; sent: unknown; failed: unknown };
    await connector.syncResult(String(msg.status), Number(msg.sent) || 0, Number(msg.failed) || 0);
    expect((storage.data.budget as { used?: number } | undefined)?.used ?? 0).toBe(0);
  });

  it("a mixed plan relays both counts", async () => {
    sentToWorker.length = 0;
    post(hookReply([{}, undefined, {}, undefined, undefined]));
    expect(sentToWorker.find((m) => m.type === "sync-result")).toEqual({ type: "sync-result", status: "done", sent: 2, failed: 3 });
  });
});
