// Isolated-world relay on https://www.shopeeanalytics.com/vn/search/market* (registered at runtime
// after the optional host is granted; ADR-126): the SA hook's answer -> service worker, plus a
// "login / challenge wall" notice. It reads no page data itself, sends nothing to the page and
// clicks nothing. The service worker ignores every tab except the one the SA run opened.

import { SA_MARKET_CHANNEL, SA_ORIGIN } from "../config";
import { saBlockedPath } from "../sa-market";

window.addEventListener("message", (event: MessageEvent) => {
  if (event.source !== window || event.origin !== SA_ORIGIN) return;
  const data = event.data as Record<string, unknown> | null;
  if (typeof data !== "object" || data === null || data.channel !== SA_MARKET_CHANNEL || data.kind !== "sa-market-answer") return;
  void chrome.runtime
    .sendMessage({ type: "sa-market-result", keyword: data.keyword, status: data.status, body: data.body, capturedAt: data.capturedAt })
    .catch(() => undefined);
});

/** A bot-check frame (e.g. a challenge iframe) on the page. */
function challengeVisible(): boolean {
  return !!document.querySelector("iframe[src*='challenge' i], iframe[src*='captcha' i], [id*='captcha' i], [class*='captcha' i]");
}

void chrome.runtime.sendMessage({ type: "sa-market-tab-ready" }).catch(() => undefined);

// A wall can appear after load (client-side redirect, overlay): look for a minute, then stop.
let checks = 0;
const timer = setInterval(() => {
  checks += 1;
  const wall = challengeVisible() ? "captcha" : saBlockedPath(location.pathname);
  if (wall) {
    clearInterval(timer);
    void chrome.runtime.sendMessage({ type: "sa-market-blocked", reason: wall }).catch(() => undefined);
  } else if (checks >= 30) clearInterval(timer);
}, 2_000);
