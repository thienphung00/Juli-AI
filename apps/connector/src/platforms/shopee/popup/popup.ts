// The toolbar popup: enter the pairing code from Juli; then what to open, what Juli reads from
// each Seller Centre page and where each page stands (0.3.17). Labels follow the seller's
// on-screen vocabulary (D31.8); the wording lives in guide.ts / labels.ts (unit-tested).

import { READER_IDS, readerActive, SA_ORIGIN_PATTERN } from "../config";
import type { Backfill, ReaderSchedule } from "../background/state";
import { adsHistoryLine, DATASET_LABELS, type Guidance, PASSWORD_RECHECK_ACTION, pageRows, problemLines, runLine, stockLine, syncGuidance, tickLine } from "./guide";
import { backfillLabel, CONSENT_REQUIRED_MESSAGE, upgradeRequiredLine } from "./labels";
import { el, fmt, openTab, send, ungrantedHosts, wireHostButton } from "../../../core/popup/shell";

interface DatasetStatus {
  dataset: string;
  last_ingest_at: string | null;
  last_period_end: string | null;
  drift: string;
  drift_detail?: { unexpected?: string[]; missing?: string[] } | null;
}

interface PopupState {
  token?: { expires_at: string; shop_id?: string };
  lastSync?: { day: string; status: string };
  backfill?: Backfill | null;
  consentBlocked?: { at: string } | null;
  upgradeRequired?: string | null;
  readers?: ReaderSchedule | null;
}

/** The answer to the last click, shown until the next render that has something newer. */
let clicked: Guidance | null = null;

function showTodo(guidance: Guidance | null): void {
  const box = el("todo");
  box.hidden = guidance === null || guidance.tone === "ok";
  if (!guidance) return;
  box.className = `card ${guidance.tone === "warn" || guidance.tone === "wait" ? "" : guidance.tone}`.trim();
  el("todo-text").textContent = guidance.text;
  const button = el<HTMLButtonElement>("todo-open");
  button.hidden = !guidance.open;
  if (guidance.open) {
    const url = guidance.open.url;
    button.textContent = guidance.open.label;
    button.onclick = () => openTab(url);
  }
}

function renderPages(state: PopupState): void {
  const shopId = state.token?.shop_id;
  const ids = READER_IDS.filter((id) => readerActive(id, shopId));
  const list = el<HTMLUListElement>("pages");
  list.replaceChildren();
  for (const row of pageRows(state.readers, ids)) {
    const li = document.createElement("li");
    const title = document.createElement(row.url ? "a" : "span");
    title.className = "title";
    title.textContent = row.title;
    if (row.url && title instanceof HTMLAnchorElement) {
      const url = row.url;
      title.href = url;
      title.addEventListener("click", (event) => {
        event.preventDefault();
        openTab(url);
      });
    }
    const tag = document.createElement("div");
    tag.className = `tag ${row.tone}`;
    tag.textContent = row.status;
    const pulls = document.createElement("div");
    pulls.className = "pulls";
    pulls.textContent = `Lấy: ${row.pulls}`;
    li.append(title, tag, pulls);
    if (row.missing) {
      const missing = document.createElement("div");
      missing.className = "missing";
      missing.textContent = row.missing;
      li.append(missing);
    }
    list.append(li);
  }
}

/**
 * Platforms whose site is reached by an optional permission (none for Shopee alone): after such a
 * pairing the second button asks for it. Shown on every render until the permission is granted.
 */
async function renderHosts(): Promise<void> {
  const wanted = await send<string[]>({ type: "optional-hosts" }).catch(() => [] as string[]);
  const missing = await ungrantedHosts(wanted);
  el("hosts").hidden = missing.length === 0;
  wireHostButton(el<HTMLButtonElement>("hosts-allow"), missing, () => void render().catch(() => undefined));
}

/**
 * ETL-I4 (Q234, ADR-126): the ShopeeAnalytics market reader stays off until the seller grants its
 * optional host once, from this button (the request is the click's first statement). Paired only.
 */
async function renderSaHost(paired: boolean): Promise<void> {
  const saMissing = paired ? await ungrantedHosts([SA_ORIGIN_PATTERN]) : [];
  el("sa-hosts").hidden = saMissing.length === 0;
  wireHostButton(el<HTMLButtonElement>("sa-allow"), saMissing, () => void render().catch(() => undefined));
}

async function render(): Promise<void> {
  await renderHosts();
  const state = await send<PopupState>({ type: "state" });
  const paired = !!state.token;
  el("pair-form").hidden = paired;
  el("paired").hidden = !paired;
  await renderSaHost(paired);
  if (!paired) return;
  el("token-expiry").textContent = fmt(state.token?.expires_at ?? null);

  const upgrade = el("upgrade");
  upgrade.hidden = !state.upgradeRequired;
  upgrade.textContent = state.upgradeRequired ? upgradeRequiredLine(state.upgradeRequired) : "";

  const consent = el("consent");
  consent.hidden = !state.consentBlocked;
  consent.textContent = state.consentBlocked ? CONSENT_REQUIRED_MESSAGE : "";

  const sync = state.lastSync ? syncGuidance(state.lastSync.status, state.lastSync.day) : null;
  el("last-sync").textContent = sync ? sync.text : "chưa đồng bộ";
  // The click's answer first (it says what to open); else the last sync when it needs the seller.
  showTodo(clicked ?? (sync && sync.tone !== "ok" && sync.tone !== "busy" ? sync : null));

  const backfill = backfillLabel(state.backfill);
  el("backfill").hidden = backfill === null;
  el("backfill").textContent = backfill ?? "";
  const readersLine = runLine(state.readers);
  // 0.3.57: the password re-check line is one action: a click shows the waiting reader's tab again
  el("readers").classList.toggle("action", readersLine === PASSWORD_RECHECK_ACTION);
  el("readers").textContent =
    readersLine ??
    "Mỗi ngày tiện ích tự mở lần lượt các trang dưới đây trong một tab nền, đọc rồi đóng lại. Bấm tên trang để xem trên Seller Centre.";
  el("last-tick").textContent = tickLine(state.readers) ?? "";
  el("stock").textContent = stockLine(state.readers) ?? "";
  el("ads-history").textContent = adsHistoryLine(state.readers) ?? "";
  renderPages(state);
  const problems = el<HTMLUListElement>("problems");
  problems.replaceChildren();
  for (const line of problemLines(state.readers, new Date(Date.now() + 7 * 3_600_000).toISOString().slice(0, 10))) {
    const li = document.createElement("li");
    li.textContent = line.text;
    problems.append(li);
  }
  problems.hidden = problems.childElementCount === 0;

  const list = el<HTMLUListElement>("datasets");
  list.replaceChildren();
  const status = await send<{ datasets?: DatasetStatus[] } | null>({ type: "server-status" }).catch(() => null);
  for (const item of status?.datasets ?? []) {
    const li = document.createElement("li");
    const why = item.drift === "drift" ? item.drift_detail?.unexpected?.[0] ?? item.drift_detail?.missing?.[0] : undefined;
    const stopped = item.drift === "drift" ? ` · tạm dừng (Seller Centre đã thay đổi${why ? `: ${why}` : ""})` : "";
    const label = (DATASET_LABELS as Record<string, string>)[item.dataset] ?? item.dataset;
    const through = item.last_period_end ? ` · số liệu đến ${item.last_period_end}` : "";
    li.textContent = `${label}: nhận lúc ${fmt(item.last_ingest_at)}${through}${stopped}`;
    list.append(li);
  }
}

el<HTMLFormElement>("pair-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const input = el<HTMLInputElement>("code");
  const error = el("pair-error");
  error.textContent = "";
  send<unknown>({ type: "pair", code: input.value })
    .then(() => {
      input.value = "";
      // The optional permission of a platform is asked by its own button (renderHosts), from a click.
      return render();
    })
    .catch((reason: unknown) => {
      const why = String((reason as Error)?.message ?? reason);
      error.textContent = why.includes("consent_required")
        ? CONSENT_REQUIRED_MESSAGE
        : "Mã không đúng hoặc đã hết hạn. Tạo mã mới trong Juli.";
    });
});

el("unpair").addEventListener("click", () => {
  void send({ type: "unpair" }).then(render);
});

// 0.3.57: "Nhập lại mật khẩu Shopee": show the reader's own tab, where Shopee asks (Juli never types it)
el("readers").addEventListener("click", () => {
  if (el("readers").classList.contains("action")) void send({ type: "show-waiting-tab" });
});

el("sync-now").addEventListener("click", () => {
  void send<string>({ type: "sync-now" }).then(async (result) => {
    clicked = syncGuidance(result);
    await render();
  });
});

void render();
// While the popup is open, follow the background run page by page.
setInterval(() => void render().catch(() => undefined), 3_000);
