// Isolated-world content script on banhang.shopee.vn. It is only a relay:
// page hook → (window.postMessage, origin-checked) → service worker, and the
// service worker's daily sync / backfill / reader-job / advisor requests → page hook. It reads no page data itself.

import { CHANNEL, SELLER_CENTRE_ORIGIN } from "../config";
import { parseJobTrigger, runFillJob } from "../fill/job-run";
import { isPasswordPrompt } from "../reader";
import { runFill } from "../fill/run";
import type { JobReply } from "../fill/job-types";
import type { FillReply } from "../../../core/fill/types";
import { isPageMessage } from "./messages";

/** a2 K2: the job this page runs (kept: Shopee's redirect after a save can drop the address's #juli-fill). */
let activeJobId: string | undefined;
/** a2 K2: the id each job's save answer carried (the page hook saw it). */
const savedRefs = new Map<string, string>();

window.addEventListener("message", (event: MessageEvent) => {
  if (!isPageMessage(event, window, SELLER_CENTRE_ORIGIN, CHANNEL)) return;
  const data = event.data as Record<string, unknown>;
  if (data.kind === "capture") {
    void chrome.runtime
      .sendMessage({ type: "capture", url: data.url, body: data.body, capturedAt: data.capturedAt })
      .catch(() => undefined);
  } else if (data.kind === "sync-result") {
    void chrome.runtime
      .sendMessage({ type: "sync-result", status: data.status, sent: data.sent, failed: data.failed })
      .catch(() => undefined);
  } else if (data.kind === "backfill-result") {
    void chrome.runtime
      .sendMessage({ type: "backfill-result", day: data.day, status: data.status, results: data.results })
      .catch(() => undefined);
  } else if (data.kind === "fill-saved") {
    // The person saved on a fill-job page: keep only the new id (digits). a2 K2: the job is
    // reported `saved` with it as `captured_ref`, and the follow loop reads it as the save's id.
    const jobId = parseJobTrigger(window.location)?.jobId ?? activeJobId;
    if (jobId && typeof data.ref === "string" && /^\d{1,20}$/.test(data.ref)) {
      savedRefs.set(jobId, data.ref);
      void chrome.runtime
        .sendMessage({ type: "fill-job-report", jobId, status: "saved", capturedRef: data.ref })
        .catch(() => undefined);
    }
  } else if (data.kind === "advisor-result") {
    // SCA-C1 (0.3.53): one Quân Sư Bán Hàng read's answer, matched by id in the service worker
    void chrome.runtime
      .sendMessage({ type: "advisor-result", id: data.id, status: data.status, http: data.http, body: data.body, login: data.login === true })
      .catch(() => undefined);
  } else if (data.kind === "reader-waiting") {
    void chrome.runtime.sendMessage({ type: "reader-waiting", reason: data.reason }).catch(() => undefined);
  } else if (data.kind === "reader-result") {
    void chrome.runtime
      .sendMessage({
        type: "reader-result",
        job: data.job,
        status: data.status,
        detail: data.detail,
        responses: data.responses,
      })
      .catch(() => undefined);
  }
});

chrome.runtime.onMessage.addListener((message) => {
  const msg = message as { type?: string; plan?: unknown; day?: unknown; job?: unknown; request?: unknown };
  if (msg?.type === "sync" && Array.isArray(msg.plan)) {
    window.postMessage({ channel: CHANNEL, kind: "sync", plan: msg.plan }, SELLER_CENTRE_ORIGIN);
  } else if (msg?.type === "backfill" && Array.isArray(msg.plan) && typeof msg.day === "string") {
    window.postMessage({ channel: CHANNEL, kind: "backfill", day: msg.day, plan: msg.plan }, SELLER_CENTRE_ORIGIN);
  } else if (msg?.type === "reader-job" && typeof msg.job === "object" && msg.job !== null) {
    window.postMessage({ channel: CHANNEL, kind: "reader-job", job: msg.job }, SELLER_CENTRE_ORIGIN);
  } else if (msg?.type === "advisor" && typeof msg.request === "object" && msg.request !== null) {
    window.postMessage({ channel: CHANNEL, kind: "advisor", request: msg.request }, SELLER_CENTRE_ORIGIN);
  }
});

void chrome.runtime.sendMessage({ type: "tab-ready" }).catch(() => undefined);

// Listing fill-in (p91 D-13): only on a product's edit page opened by Juli's button
// ("#juli-fill=<card code>"). Everything else returns at once. It never clicks or saves.
function startFill(): void {
  const go = () => {
    if (parseJobTrigger(window.location)) return startJob();
    void runListingFill();
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", go, { once: true });
  else go();
}

// A queued fill job (P97 D85.6): `#juli-fill=<job id>` on one of the allowed pages.
function startJob(): void {
  const send = async (message: Record<string, unknown>) => (await chrome.runtime.sendMessage(message).catch(() => undefined)) as { ok?: boolean; value?: unknown } | undefined;
  activeJobId = parseJobTrigger(window.location)?.jobId;
  void runFillJob({
    savedRef: () => (activeJobId ? (savedRefs.get(activeJobId) ?? null) : null),
    doc: document,
    loc: window.location,
    ask: async (jobId): Promise<JobReply> => {
      const answer = await send({ type: "fill-job-request", jobId });
      return answer?.ok && answer.value ? (answer.value as JobReply) : { ok: false, reason: "error" };
    },
    report: async (jobId, status, error, progress, detail, ref) => {
      const answer = await send({
        type: "fill-job-report",
        jobId,
        status,
        ...(error ? { error } : {}),
        ...(progress ? { progress } : {}),
        ...(detail ? { detail } : {}),
        ...(ref ? { capturedRef: ref } : {}),
      });
      const value = answer?.ok === true ? (answer.value as { cardDone?: unknown } | undefined) : undefined;
      return typeof value?.cardDone === "boolean" ? { cardDone: value.cardDone } : undefined;
    },
    // contract D: what the page shows Shopee holds now (the service worker validates and posts)
    postCurrent: async (rows) => {
      const answer = await send({ type: "current-values", rows });
      return answer?.ok === true && answer.value === "posted";
    },
    halt: async (jobId) => {
      await send({ type: "fill-job-halt", jobId });
    },
    passwordPrompt: () => isPasswordPrompt(document.body?.innerText ?? ""),
    sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
    now: () => Date.now(),
  }).catch(() => undefined);
}

function runListingFill(): void {
  void runFill({
    doc: document,
    loc: window.location,
    ask: async (trigger): Promise<FillReply> => {
      const answer = (await chrome.runtime
        .sendMessage({ type: "fill-request", code: trigger.code, itemId: trigger.itemId })
        .catch(() => undefined)) as { ok?: boolean; value?: FillReply } | undefined;
      return answer?.ok && answer.value ? answer.value : { ok: false, reason: "error" };
    },
    panel: { copy: (text) => navigator.clipboard.writeText(text) },
    sleep: (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
    now: () => Date.now(),
  }).catch(() => undefined);
}
// Re-injected into an already-open tab after an update (0.3.19): relay only, never a fill.
if ((globalThis as Record<string, unknown>).__juliReinjected !== true) startFill();
