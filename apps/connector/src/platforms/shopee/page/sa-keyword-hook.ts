// Runs in the PAGE world of https://www.shopeeanalytics.com/vn/search/keyword* (registered at runtime,
// MAIN, document_start, only after the seller granted the optional SA host; ADR-126 keyword half).
// It wraps fetch / XMLHttpRequest and watches ONE thing: the page's own POST /api/keyword_planner/
// answer, reduced to a verdict (`classifySaPlanner`: the wall, or "no data"). The answer's body never
// leaves the page. It sends no request of its own, reads no cookie / storage, clicks nothing and logs
// nothing in. The verdict goes to the relay with window.postMessage (target origin pinned to SA).

import { SA_KEYWORD_CHANNEL, SA_ORIGIN } from "../config";
import { classifySaPlanner, saKeywordPlannerCall } from "../sa-keyword";

function emit(status: number, body: unknown): void {
  const verdict = classifySaPlanner(status, body);
  window.postMessage({ channel: SA_KEYWORD_CHANNEL, kind: "sa-keyword-planner", status, wall: verdict.wall, empty: verdict.empty }, SA_ORIGIN);
}

const originalFetch = window.fetch.bind(window);
window.fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
  const raw = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
  const method = init?.method ?? (input instanceof Request ? input.method : "GET");
  const response = await originalFetch(input, init);
  if (saKeywordPlannerCall(raw, method)) {
    response
      .clone()
      .json()
      .then((body: unknown) => emit(response.status, body))
      .catch(() => emit(response.status, null));
  }
  return response;
};

const watched = new WeakSet<XMLHttpRequest>();
const originalOpen = XMLHttpRequest.prototype.open;
XMLHttpRequest.prototype.open = function open(this: XMLHttpRequest, method: string, url: string | URL, ...rest: unknown[]): void {
  if (saKeywordPlannerCall(String(url), method)) watched.add(this);
  (originalOpen as (...args: unknown[]) => void).call(this, method, url, ...rest);
};
const originalSend = XMLHttpRequest.prototype.send;
XMLHttpRequest.prototype.send = function send(this: XMLHttpRequest, body?: Document | XMLHttpRequestBodyInit | null): void {
  if (watched.has(this)) {
    this.addEventListener("loadend", () => {
      let parsed: unknown = null;
      try {
        parsed = this.responseType === "json" ? this.response : JSON.parse(typeof this.response === "string" ? this.response : this.responseText);
      } catch {
        parsed = null;
      }
      emit(this.status, parsed);
    });
  }
  originalSend.call(this, body ?? null);
};
