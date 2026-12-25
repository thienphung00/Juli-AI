// Isolated-world relay on https://www.shopeeanalytics.com/vn/search/keyword* (registered at runtime
// after the optional SA host is granted; ADR-126 keyword half). It reads the page's server-rendered
// `#keyword-summary` card (`readSaKeywordCard`), waits for the hook's planner verdict (then a moment
// for the "hết 5 lượt" modal), and sends ONE verdict to the service worker: the wall, or the parsed
// card. Only the parsed fields leave the page. It sends nothing to the page and clicks nothing. The
// service worker ignores every tab except the one the keyword run opened.

import { SA_KEYWORD_CHANNEL, SA_KEYWORD_SETTLE_MS, SA_KEYWORD_WAIT_MS, SA_ORIGIN } from "../config";
import { decideSaKeywordPage } from "../sa-keyword";
import { saBlockedPath } from "../sa-market";

let plannerWall: string | null = null;
let sent = false;
let timer: ReturnType<typeof setTimeout> | undefined;

/** A bot-check frame (e.g. a challenge iframe) on the page. */
function challengeVisible(): boolean {
  return !!document.querySelector("iframe[src*='challenge' i], iframe[src*='captcha' i], [id*='captcha' i], [class*='captcha' i]");
}

function decide(): void {
  if (sent) return;
  if (document.readyState === "loading") {
    schedule(500);
    return;
  }
  sent = true;
  const tabWall = saBlockedPath(location.pathname) ?? (challengeVisible() ? "captcha" : null);
  const { wall, card } = decideSaKeywordPage(document, tabWall ?? plannerWall);
  const keyword = new URL(location.href).searchParams.get("keyword");
  void chrome.runtime.sendMessage({ type: "sa-keyword-result", keyword, wall, card, capturedAt: Date.now() }).catch(() => undefined);
}

function schedule(ms: number): void {
  if (timer !== undefined) clearTimeout(timer);
  timer = setTimeout(decide, ms);
}

window.addEventListener("message", (event: MessageEvent) => {
  if (event.source !== window || event.origin !== SA_ORIGIN) return;
  const data = event.data as Record<string, unknown> | null;
  if (typeof data !== "object" || data === null || data.channel !== SA_KEYWORD_CHANNEL || data.kind !== "sa-keyword-planner") return;
  plannerWall = typeof data.wall === "string" && data.wall ? data.wall : null;
  schedule(SA_KEYWORD_SETTLE_MS);
});

function ready(): void {
  void chrome.runtime.sendMessage({ type: "sa-keyword-tab-ready" }).catch(() => undefined);
  if (timer === undefined) schedule(SA_KEYWORD_WAIT_MS); // no planner answer: the HTML alone decides
}

if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", ready, { once: true });
else ready();
