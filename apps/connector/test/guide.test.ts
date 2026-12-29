// Connector 0.3.17: the popup says which page to open, what each page gives Juli, and where it stands.
import { describe, expect, it } from "vitest";
import { READER_DATASETS, READER_IDS, type ReaderId } from "../src/platforms/shopee/config";
import type { ReaderSchedule } from "../src/platforms/shopee/background/state";
import { DATASET_LABELS, outcomeStatus, pageRows, READER_GUIDE, runLine, SYNC_PAGE, syncGuidance, tickResultLabel, problemLabel } from "../src/platforms/shopee/popup/guide";
import { readersLabel } from "../src/platforms/shopee/popup/labels";
import { READER_PAGES } from "../src/platforms/shopee/endpoints";

const NOW = Date.UTC(2026, 10, 13, 2, 0, 0);

describe("guide coverage", () => {
  it("every reader page has a menu title, what it reads, and the same path the scheduler opens", () => {
    for (const id of READER_IDS) {
      const guide = READER_GUIDE[id];
      expect(guide.title.length).toBeGreaterThan(3);
      expect(guide.pulls.length).toBeGreaterThan(10);
      if (guide.path) expect(guide.path).toBe(READER_PAGES[id].path);
    }
  });

  it("every dataset a reader posts has a seller-facing name", () => {
    for (const id of READER_IDS) for (const dataset of READER_DATASETS[id]) expect(DATASET_LABELS[dataset]).toBeTruthy();
  });

  it("the order page promises no buyer data", () => {
    expect(READER_GUIDE.orders.pulls).toContain("Không lấy tên, địa chỉ, số điện thoại người mua");
  });
});

describe("Đồng bộ hôm qua says what to do", () => {
  it("no Seller Centre tab: names the page and offers to open it", () => {
    const g = syncGuidance("no_tab");
    expect(g.text).toContain("Phân Tích Bán Hàng › Truy cập");
    expect(g.text).toContain("tab nền");
    expect(g.open?.url).toBe("https://banhang.shopee.vn/datacenter/traffic/overview");
    // 0.3.19: the traffic reader reads it in its own tab, so this is a wait, not a warning
    expect(g.tone).toBe("wait");
  });

  it("a tab that loaded no data page yet: open the Truy cập page in it", () => {
    const g = syncGuidance("needs_data_page", "2026-11-12");
    expect(g.text).toContain("Truy cập");
    expect(g.open).toBeDefined();
  });

  it("done says what was read; busy / budget / blocked / consent say why it waits", () => {
    expect(syncGuidance("done", "2026-11-12").text).toContain("ngày 2026-11-12");
    expect(syncGuidance("done").tone).toBe("ok");
    expect(syncGuidance("busy").text).toContain("tab nền");
    expect(syncGuidance("budget_spent").text).toContain("Ngày mai");
    expect(syncGuidance("blocked").open?.label).toBe("Mở Seller Centre");
    expect(syncGuidance("consent_required").text).toContain("quyền");
    expect(syncGuidance("already_synced", "2026-11-12").tone).toBe("ok");
  });
});

describe("report pages and their state", () => {
  const ids: ReaderId[] = ["products", "ads", "affiliate", "health"];

  it("today's run: reading now, done, waiting its turn; untouched pages keep the last run's day", () => {
    const readers: ReaderSchedule = {
      adsDone: [],
      run: {
        day: "2026-11-13",
        startedAt: NOW,
        jobs: [{ id: "products" }, { id: "ads", days: ["2026-11-12"] }, { id: "affiliate" }],
        index: 1,
        current: { tabId: 7, openedAt: NOW },
        outcomes: { products: "done:item_catalog=posted,item_snapshot=posted" },
      },
      lastRun: { day: "2026-11-12", at: "x", outcomes: { health: "timeout" } },
    };
    const rows = pageRows(readers, ids);
    expect(rows.map((r) => [r.id, r.tone])).toEqual([
      ["products", "ok"],
      ["ads", "busy"],
      ["affiliate", "wait"],
      ["health", "wait"],
    ]);
    expect(rows[3]!.status).toContain("2026-11-12");
    expect(rows[0]!.url).toBe("https://banhang.shopee.vn/portal/product/list/all");
    expect(runLine(readers, NOW)).toContain("trang 2/3");
    expect(runLine(readers, NOW)).toContain("Quảng Cáo Shopee");
  });

  it("a page never read says so; a block names the page and the fix", () => {
    expect(pageRows(undefined, ["vouchers"])[0]!.status).toBe("Chưa có kết quả");
    const blocked: ReaderSchedule = { adsDone: [], blocked: { at: "x", reason: "captcha", page: "orders", until: NOW + 1 } };
    expect(runLine(blocked, NOW)).toContain("CAPTCHA");
    expect(runLine(blocked, NOW)).toContain("Đơn hàng");
  });

  it("outcomes in the seller's words", () => {
    expect(outcomeStatus("done:a=posted").tone).toBe("ok");
    expect(outcomeStatus("done:a=posted,b=drift").tone).toBe("warn");
    expect(outcomeStatus("no_orders").status).toContain("Không có gì");
    expect(outcomeStatus("waiting_budget").status).toContain("ngày mai");
    expect(outcomeStatus("blocked_captcha").status).toContain("CAPTCHA");
    // 0.3.22: a wall on one page only
    expect(outcomeStatus("blocked:login")).toEqual({ status: "Đăng nhập lại để đọc trang này", tone: "warn" });
    expect(outcomeStatus("blocked:captcha").status).toContain("CAPTCHA");
    expect(outcomeStatus("needs_data_page:affiliate_conversion").tone).toBe("wait");
    expect(outcomeStatus("error:boom").tone).toBe("warn");
  });
});

describe("0.3.56 (D733): a lane cap and a lost session in the owner's words", () => {
  const LANE = "Đủ lượt hôm nay";
  const SESSION = "Cần đăng nhập lại Seller Centre";
  it("the reader line: waiting_lane is muted, waiting_budget keeps its own words", () => {
    expect(outcomeStatus("waiting_lane")).toEqual({ status: LANE, tone: "muted" });
    expect(outcomeStatus("waiting_lane|done:a=posted")).toEqual({ status: LANE, tone: "muted" });
    expect(problemLabel("waiting_lane")).toBe(LANE);
    expect(outcomeStatus("waiting_budget").status).toBe("Hết lượt đọc hôm nay, đọc tiếp ngày mai");
    expect(problemLabel("waiting_budget")).toBe("Hết lượt hôm nay");
  });
  it("the run line (last tick) says it without a raw code", () => {
    expect(tickResultLabel("lane_cap")).toBe(LANE);
    expect(tickResultLabel("session_dead")).toBe(SESSION);
    expect(tickResultLabel("budget_spent")).toBe("hết lượt đọc hôm nay");
  });
  it("the sync line: lane cap muted, lost session warning, no raw code", () => {
    expect(syncGuidance("lane_cap", "2026-12-26")).toEqual({ text: LANE, tone: "muted" });
    expect(syncGuidance("session_dead", "2026-12-26")).toEqual({ text: SESSION, tone: "warn" });
    for (const text of [LANE, SESSION]) expect(text).not.toMatch(/lane_cap|session_dead|budget/);
  });
});

describe("0.3.25: the Phân tích bán hàng password dialog", () => {
  const LINE = "Xác nhận mật khẩu Shopee một lần trong Phân tích bán hàng";
  it("outcomes, the run line and the stop line each say: confirm the Shopee password once", () => {
    expect(outcomeStatus("blocked:password_recheck")).toEqual({ status: LINE, tone: "warn" });
    const stopped: ReaderSchedule = { adsDone: [], blocked: { at: "x", reason: "password_recheck", page: "shop_totals", until: NOW + 1 } };
    expect(runLine(stopped, NOW)).toContain("xác nhận mật khẩu Shopee một lần");
    expect(readersLabel(stopped, NOW)).toContain("xác nhận mật khẩu Shopee một lần");
    expect(runLine(stopped, NOW)).not.toContain("đăng nhập lại");
  });
});
