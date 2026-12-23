// @vitest-environment jsdom
// ETL-I4 (D601) phase 1: the SA page hook keeps the page's OWN /api/market/index.php answer. It never
// calls the endpoint itself, never clicks and never logs in (A1).
import { afterEach, describe, expect, it, vi } from "vitest";
import { SA_MARKET_CHANNEL, SA_ORIGIN } from "../src/platforms/shopee/config";
import { trimSaMarketBody } from "../src/platforms/shopee/sa-market";
import fixture from "./fixtures/sa-market/market_index.json";

const sources = import.meta.glob(
  ["../src/platforms/shopee/page/sa-market-hook.ts", "../src/platforms/shopee/content/sa-market-content.ts", "../src/platforms/shopee/sa-market.ts", "../src/platforms/shopee/background/sa-market.ts"],
  { query: "?raw", import: "default", eager: true },
) as Record<string, string>;
const stripComments = (src: string) => src.replace(/\/\*[\s\S]*?\*\//g, "").replace(/^\s*\/\/.*$/gm, "");

const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

afterEach(() => {
  vi.restoreAllMocks();
  vi.resetModules();
});

describe("the SA market hook", () => {
  it("sends no request of its own; passes the page's call through once and relays the trimmed answer", async () => {
    const pageFetch = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => new Response(JSON.stringify(fixture), { status: 200 }));
    window.fetch = pageFetch as unknown as typeof window.fetch;
    const posted = vi.spyOn(window, "postMessage").mockImplementation(() => undefined);
    await import("../src/platforms/shopee/page/sa-market-hook");
    await settle();
    expect(pageFetch).not.toHaveBeenCalled(); // loading the hook fetches nothing

    const call = "/api/market/index.php?q=noi%20chien&limit=20&offset=0&sort=revenue_all";
    const response = await window.fetch(call);
    await settle();
    await settle();
    expect(pageFetch).toHaveBeenCalledTimes(1);
    expect(pageFetch.mock.calls[0]?.[0]).toBe(call);
    expect(await response.json()).toEqual(fixture); // the page gets its answer untouched
    expect(posted).toHaveBeenCalledTimes(1);
    const [message, origin] = posted.mock.calls[0] as unknown as [Record<string, unknown>, string];
    expect(origin).toBe(SA_ORIGIN);
    expect(message).toMatchObject({ channel: SA_MARKET_CHANNEL, kind: "sa-market-answer", keyword: "noi chien", status: 200 });
    expect(message.body).toEqual(trimSaMarketBody(fixture));
  });

  it("ignores every other call of the page", async () => {
    const pageFetch = vi.fn(async () => new Response("{}", { status: 200 }));
    window.fetch = pageFetch as unknown as typeof window.fetch;
    const posted = vi.spyOn(window, "postMessage").mockImplementation(() => undefined);
    await import("../src/platforms/shopee/page/sa-market-hook");
    await window.fetch("/api/market/history.php?ids=1,2");
    await window.fetch("/api/market/index.php?q=x&limit=20&offset=20");
    await settle();
    expect(pageFetch).toHaveBeenCalledTimes(2);
    expect(posted).not.toHaveBeenCalled();
  });

  it.each(Object.entries(sources))("%s never clicks, builds UI events, submits forms or calls an SA endpoint itself", (name, source) => {
    const code = stripComments(source);
    for (const banned of [
      /\.(click|focus|blur|submit|requestSubmit)\s*\(/,
      /new\s+(\w+\.)?(Mouse|Pointer|Keyboard|Touch|Focus|Wheel|Drag)Event/,
      /dispatchEvent\s*\(/,
      /new\s+XMLHttpRequest/,
      /keyword_planner/,
      /password|dang-?nhap\s*\(/i,
    ]) {
      expect(code, `${name}: ${banned}`).not.toMatch(banned);
    }
    // the only fetch in the hook is the page's own call passed through the wrapper
    const fetchCalls = code.match(/\bfetch\s*\(/g) ?? [];
    expect(fetchCalls, name).toEqual([]);
  });

  it("covers the four SA sources", () => {
    expect(Object.keys(sources)).toHaveLength(4);
  });
});
