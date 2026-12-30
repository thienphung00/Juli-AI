import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { DoLuongView } from "../do-luong";
import { ThucHienView, detailOf, readerBlockText, valueText } from "../thuc-hien";
import { fakeReco } from "../../../lib/shopee-decisions/__tests__/fixtures";
import type { ExecutionCard, ExecutionStates, MeasurementCard, MeasurementStates } from "../../../lib/shopee-decisions/types";
import { renderReco } from "./harness";
import { clearAllCaches, writeCached } from "../../../lib/cache/store";
import { metricLabel } from "../../../lib/metrics";

const exec = (over: Partial<ExecutionCard>): ExecutionCard => ({
  card_id: "c1", code: "JC-2611-0001", title: "Tiêu đề đưa găng tay sinh học lên đầu", family: "listing", family_label: "Listing · Tiêu đề", change_kind: "title", product_id: "P1",
  state: "cho_dien", completed: 1, bad: null, fields: { filled: 0, total: 1 }, jobs: { total: 1, filled: 0, saved: 0, failed: 0 }, noun: "tiêu đề", not_seen: false, mismatch: null,
  executed_at: null, verified_at: null, measure_start: null, measure_days: null, open_job: { id: "11111111-2222-4333-8444-555555555555", open_path: "/portal/product/1" }, ...over,
});
const states = (cards: ExecutionCard[]): ExecutionStates => ({
  platform: "shopee", connector: { version: "0.3.18", last_check_at: "2026-11-13T09:05:00", connected: true, seller_centre_open: true }, cards, counts: {},
});

describe("Thực hiện", () => {
  it("shows the Connector bar and the four-step progress per state", async () => {
    const cards = [
      exec({ card_id: "a" }),
      exec({ card_id: "b", state: "da_dien", completed: 2, fields: { filled: 3, total: 4 } }),
      exec({ card_id: "c", state: "khop", completed: 4, measure_start: "2026-11-14", measure_days: 30 }),
      exec({ card_id: "d", state: "lech", completed: 3, bad: 3, mismatch: { field: "daily_budget", observed: 100000, expected: 80000 } }),
    ];
    const onCount = vi.fn();
    renderReco(<ThucHienView onCount={onCount} />, fakeReco({ execution: states(cards) }));
    const bar = await screen.findByTestId("sd-th-bar");
    expect(bar).toHaveTextContent("Juli Connector 0.3.18");
    expect(bar).toHaveTextContent("Seller Centre đang mở");
    expect(bar).toHaveTextContent("09:05");
    expect(within(bar).getByRole("button", { name: "Đối chiếu ngay" })).toBeEnabled();
    expect(screen.getByTestId("sd-th-state-a")).toHaveTextContent("Chờ điền");
    expect(screen.getByTestId("sd-th-detail-a")).toHaveTextContent("0/1 đã điền");
    expect(screen.getByTestId("sd-th-state-b")).toHaveTextContent("Đã điền · chờ bạn lưu");
    expect(screen.getByTestId("sd-th-detail-b")).toHaveTextContent("3/4 đã điền");
    expect(screen.getByTestId("sd-th-detail-c")).toHaveTextContent("Đo từ 14/11 · 30 ngày");
    expect(screen.getByTestId("sd-th-state-d")).toHaveTextContent("Lệch Seller Centre");
    expect(screen.getByTestId("sd-th-detail-d")).toHaveTextContent("Seller Centre 100,000 đ/ngày · thẻ 80,000 đ/ngày");
    expect(screen.getByTestId("sd-th-step-d-4").className).toContain("sd-th-step--bad");
    expect(screen.getByTestId("sd-th-step-c-4").className).toContain("sd-th-step--done");
    expect(screen.getByTestId("sd-th-step-a-2").className).not.toContain("--done");
    await waitFor(() => expect(onCount).toHaveBeenCalledWith(4));
  });

  it("a reverted card says Đã hoàn tác, with no progress steps and nothing left to do", async () => {
    renderReco(<ThucHienView />, fakeReco({ execution: states([exec({ card_id: "r", state: "hoan_tac", completed: 4, reverted: true, executed_at: "2026-11-14T03:00:00Z" })]) }));
    expect(await screen.findByTestId("sd-th-state-r")).toHaveTextContent("Đã hoàn tác");
    expect(screen.getByTestId("sd-th-detail-r")).toHaveTextContent("Đã dừng đo lường");
    expect(screen.queryByTestId("sd-th-steps-r")).toBeNull();
    expect(screen.queryByRole("button", { name: "Đã làm" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Mở Seller Centre" })).toBeNull();
  });

  it("opens Seller Centre from the fill job, and keeps the endpoints that do not exist disabled", async () => {
    renderReco(<ThucHienView />, fakeReco({ execution: states([exec({ card_id: "a" }), exec({ card_id: "d", state: "lech", completed: 3, bad: 3, mismatch: { field: "daily_budget", observed: 1, expected: 2 } })]) }));
    const a = await screen.findByTestId("sd-th-a");
    const open = within(a).getByRole("link", { name: "Mở Seller Centre" });
    expect(open.getAttribute("href")).toContain("/portal/product/1#");
    const d = screen.getByTestId("sd-th-d");
    expect(within(d).getByRole("button", { name: "Dùng số Seller Centre" })).toBeDisabled();
    expect(within(d).getByRole("button", { name: "Điền lại" })).toBeDisabled();
  });

  it("marks Đã làm through the card API; read-only hosts cannot", async () => {
    const reco = fakeReco({ execution: states([exec({ card_id: "b", state: "da_dien", completed: 2, fields: { filled: 1, total: 1 } })]) });
    const { unmount } = renderReco(<ThucHienView />, reco);
    fireEvent.click(await screen.findByRole("button", { name: "Đã làm" }));
    await waitFor(() => expect(reco.calls.some((c) => c.name === "executed" && c.args[0] === "b")).toBe(true));
    unmount();
    renderReco(<ThucHienView />, fakeReco({ execution: states([exec({ card_id: "b", state: "da_dien", completed: 2 })]) }), { readOnly: true });
    expect(await screen.findByRole("button", { name: "Đã làm" })).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Mở Seller Centre" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Mở Seller Centre" })).toBeNull();
  });

  it("formats values by field", () => {
    expect(valueText("daily_budget", 80000)).toBe("80,000 đ/ngày");
    expect(valueText("min_spend", 90000)).toBe("90,000 đ");
    expect(valueText("title", "A")).toBe("A");
    expect(detailOf(exec({ state: "da_dien", not_seen: true }))).toBe("Chưa thấy thay đổi");
  });
});

const measure = (over: Partial<MeasurementCard>): MeasurementCard => ({
  card_id: "m1", code: null, title: "Voucher giảm 5 %", family: "voucher", family_label: "Ưu đãi · Voucher", change_kind: "min_spend_voucher", product_id: "P1",
  started: "2026-10-20", ends: "2026-11-19", days: 30, days_measured: 9, done: false, verdict: "dang_do", impact_pct: null,
  lift: { p10: 0.05, p50: 0.1, p90: 0.15 }, actual: null, metrics: [], partial: false, label: null, ...over,
});
const meas = (cards: MeasurementCard[]): MeasurementStates => ({ platform: "shopee", cards });

describe("Đo lường", () => {
  const actual = (thuc: number, hien: number, final: boolean, verdict?: string) => ({
    metrics: { profit: { thuc_te: thuc, hien_tai: hien, delta: thuc - hien, delta_pct: ((thuc - hien) / hien) * 100, days_measured: 30, days: 30 }, gmv: { thuc_te: 9_000_000, hien_tai: 8_000_000, delta: 1_000_000, delta_pct: 12.5, days_measured: 30, days: 30 } },
    days_measured: 30, days: 30, label: final ? "Đã đo 30/30 ngày" : "Đã đo 9/30 ngày", final, verdict: verdict ? { key: "k", label: verdict } : null,
  });

  it("shows days measured, Thực tế against hiện tại (no range), chips with change and the final verdict", async () => {
    const cards = [
      measure({ card_id: "run", data_days_measured: 9 }),
      measure({ card_id: "in", days_measured: 30, done: true, verdict: "trong_khoang", actual: actual(2_100_000, 1_900_000, true, "Trong khoảng"), label: "Đã đo 30/30 ngày", measured_with: ["GIA-1", "DS-01b"], metrics: [{ metric: "aov", change_pct: 0.08 }] }),
      measure({ card_id: "low", days_measured: 30, done: true, verdict: "duoi_khoang", actual: actual(-300_000, 100_000, true, "Dưới khoảng"), metrics: [{ metric: "orders", change_pct: -0.04 }] }),
    ];
    renderReco(<DoLuongView />, fakeReco({ measurements: meas(cards) }));
    expect(await screen.findByTestId("sd-dl-days-run")).toHaveTextContent("9/30");
    expect(screen.getByTestId("sd-dl-verdict-run")).toHaveTextContent("Đang đo");
    expect(screen.getByTestId("sd-dl-verdict-in")).toHaveTextContent("Trong khoảng");
    expect(screen.getByTestId("sd-dl-verdict-low")).toHaveTextContent("Dưới khoảng");
    const row = screen.getByTestId("sd-dl-in");
    expect(screen.getByTestId("sd-dl-ac-in-profit")).toHaveTextContent("Thực tế: 2,100,000 đ · hiện tại: 1,900,000 đ · +200,000 đ (+10.5 %)");
    expect(screen.getByTestId("sd-dl-ac-in-gmv")).toHaveTextContent("Thực tế: 9,000,000 đ · hiện tại: 8,000,000 đ · +1,000,000 đ (+12.5 %)");
    expect(screen.getByTestId("sd-dl-ac-in-label")).toHaveTextContent("Đã đo 30/30 ngày");
    expect(screen.getByTestId("sd-dl-ac-in-with")).toHaveTextContent("đo chung với GIA-1, DS-01b");
    expect(screen.queryByTestId("sd-dl-ac-low-with")).toBeNull();
    expect(row).not.toHaveTextContent("Khoảng");
    expect(row).toHaveTextContent("AOV");
    expect(row).toHaveTextContent("▲ 8.0 %");
    expect(screen.getByTestId("sd-dl-low")).toHaveTextContent("▼ 4.0 %");
  });

  it("gives the Tối ưu button only to finished cards", async () => {
    renderReco(<DoLuongView />, fakeReco({ measurements: meas([measure({ card_id: "run" }), measure({ card_id: "done", done: true, verdict: "vuot_khoang" })]) }));
    await screen.findByTestId("sd-dl-run");
    expect(screen.queryByTestId("sd-dl-opt-run")).toBeNull();
    expect(within(screen.getByTestId("sd-dl-opt-done")).getByRole("button", { name: "Tối ưu" })).toBeEnabled();
  });

  it("disables Tối ưu on a read-only host", async () => {
    renderReco(<DoLuongView />, fakeReco({ measurements: meas([measure({ card_id: "done", done: true, verdict: "trong_khoang" })]) }), { readOnly: true });
    expect(await screen.findByRole("button", { name: "Tối ưu" })).toBeDisabled();
  });

  it("a running card shows Đã đo k/N ngày and no verdict amount before the end", async () => {
    renderReco(<DoLuongView />, fakeReco({ measurements: meas([measure({ card_id: "run", actual: actual(500_000, 450_000, false) })]) }));
    expect(await screen.findByTestId("sd-dl-ac-run-label")).toHaveTextContent("Đã đo 9/30 ngày");
    expect(screen.queryByTestId("sd-dl-ac-run-verdict")).toBeNull();
    expect(screen.getByTestId("sd-dl-verdict-run")).toHaveTextContent("Đang đo");
  });

  it("an unproven start shows a dash for the days and for the metric change, never 0 or a number", async () => {
    const card = measure({ card_id: "unp", days_measured: null, data_days_measured: null, start_unproven: true, done: true, verdict: "trong_khoang", metrics: [{ metric: "aov", change_pct: null }] });
    renderReco(<DoLuongView />, fakeReco({ measurements: meas([card, measure({ card_id: "ok", data_days_measured: 9, metrics: [{ metric: "aov", change_pct: 0.08 }] })]) }));
    expect(await screen.findByTestId("sd-dl-days-unp")).toHaveTextContent("—");
    expect(screen.getByTestId("sd-dl-shift-unp-aov")).toHaveTextContent("—");
    expect(screen.getByTestId("sd-dl-verdict-unp")).toHaveTextContent("Trong khoảng");
    expect(screen.getByTestId("sd-dl-days-ok")).toHaveTextContent("9/30");
    expect(screen.queryByTestId("sd-dl-shift-ok-aov")).toBeNull();
  });

  // B4 (owner 30/11): an applied ads card reads Thực tế against Dự kiến on its campaign's own days
  const adsActual = (profitReal: number) => {
    const m = (thuc_te: number | null, du_kien: number | null) => ({ thuc_te, du_kien, delta: thuc_te === null || du_kien === null ? null : thuc_te - du_kien, days_measured: 4, days: 7 });
    return {
      kind: "ads", card_id: "ads", campaign_key: "c1",
      metrics: { spend: m(240_000, 200_000.4), orders: m(9, 7.6), gmv: m(1_800_000, 1_520_000), cpa: m(26_667, 26_316), profit: m(profitReal, 180_000) },
      profit_per_order: 50_000, profit_per_order_basis: "stored", days_measured: 4, days: 7, label: "Đã đo 4/7 ngày", final: false, from: "2026-11-12", to: "2026-11-15",
    };
  };

  it("B4: an ads card shows Chi phí, Đơn, GMV, CPA and Lợi nhuận sau quảng cáo, Thực tế against Dự kiến", async () => {
    const card = measure({ card_id: "ads", family: "ads", family_label: "Quảng cáo", change_kind: "roas_target", title: "Mục tiêu ROAS 7.2", ads_actual: adsActual(210_000) });
    renderReco(<DoLuongView />, fakeReco({ measurements: meas([card]) }));
    const ads = await screen.findByTestId("sd-dl-ads-ads");
    expect(screen.getByTestId("sd-dl-ads-ads-spend")).toHaveTextContent(`${metricLabel("cost_ads_campaign")}: Thực tế 240,000 đ · dự kiến 200,000 đ`);
    expect(screen.getByTestId("sd-dl-ads-ads-orders")).toHaveTextContent("Đơn quảng cáo: Thực tế 9 đơn · dự kiến 8 đơn");
    expect(screen.getByTestId("sd-dl-ads-ads-gmv")).toHaveTextContent("GMV: Thực tế 1,800,000 đ · dự kiến 1,520,000 đ");
    expect(screen.getByTestId("sd-dl-ads-ads-cpa")).toHaveTextContent("CPA: Thực tế 26,667 đ · dự kiến 26,316 đ");
    expect(screen.getByTestId("sd-dl-ads-ads-profit")).toHaveTextContent("Lợi nhuận sau quảng cáo: Thực tế 210,000 đ · dự kiến 180,000 đ");
    expect(screen.getByTestId("sd-dl-ads-ads-label")).toHaveTextContent("Đã đo 4/7 ngày");
    // one block per card: the ads lines replace the product lines; no basis / explanation text
    expect(screen.queryByTestId("sd-dl-ac-ads")).toBeNull();
    expect(ads).not.toHaveTextContent(/stored|current|lợi nhuận mỗi đơn|ước tính/i);
  });

  it("B4: a loss after ads reads red; a missing figure reads —", async () => {
    const a = adsActual(-40_000);
    const card = measure({ card_id: "ads", family: "ads", ads_actual: { ...a, metrics: { ...a.metrics, cpa: { thuc_te: null, du_kien: 26_316, delta: null, days_measured: 4, days: 7 } } } });
    renderReco(<DoLuongView />, fakeReco({ measurements: meas([card]) }));
    const profit = await screen.findByTestId("sd-dl-ads-ads-profit");
    expect(profit).toHaveTextContent("Thực tế −40,000 đ");
    expect(profit.querySelector(".sa-tone--down")).not.toBeNull();
    expect(screen.getByTestId("sd-dl-ads-ads-cpa")).toHaveTextContent("CPA: Thực tế — · dự kiến 26,316 đ");
  });

  it("B4: a card without ads_actual keeps the product lines", async () => {
    renderReco(<DoLuongView />, fakeReco({ measurements: meas([measure({ card_id: "run", actual: actual(500_000, 450_000, false), ads_actual: null })]) }));
    expect(await screen.findByTestId("sd-dl-ac-run")).toBeInTheDocument();
    expect(screen.queryByTestId("sd-dl-ads-run")).toBeNull();
  });

  // B10-measure-frontend-a1: the screen shows a1's figures as sent; it computes none of them
  it("a1: the ads ROAS row is the server's figure, and a dash when the server sends none", async () => {
    const a = adsActual(210_000);
    const roas = { thuc_te: 7.4999, du_kien: null, delta: null, days_measured: 4, days: 7 };
    renderReco(<DoLuongView />, fakeReco({ measurements: meas([measure({ card_id: "ads", family: "ads", ads_actual: { ...a, metrics: { ...a.metrics, roas } } })]) }));
    expect(await screen.findByTestId("sd-dl-ads-ads-roas")).toHaveTextContent(`${metricLabel("roas_direct")}: Thực tế 7.5 · dự kiến —`);
  });

  it("a1: the margin row is the server's margin_pct and Δ in points, labelled by the registry", async () => {
    const margin = { thuc_te: 12.3, hien_tai: 10.1, delta: 2.2, delta_pct: 21.78, days_measured: 30, days: 30 };
    const base = actual(2_100_000, 1_900_000, true, "Trong khoảng");
    renderReco(<DoLuongView />, fakeReco({ measurements: meas([measure({ card_id: "mg", actual: { ...base, metrics: { ...base.metrics, margin_pct: margin } } })]) }));
    expect(await screen.findByTestId("sd-dl-ac-mg-margin_pct")).toHaveTextContent(`${metricLabel("margin")}: Thực tế 12.3 % · hiện tại 10.1 % · +2.2 điểm`);
    renderReco(<DoLuongView />, fakeReco({ measurements: meas([measure({ card_id: "nm", actual: base })]) }));
    expect(await screen.findByTestId("sd-dl-ac-nm-margin_pct")).toHaveTextContent(`${metricLabel("margin")}: Thực tế —`);
  });

  it("a1 (D423): a closed frozen card renders exactly its stored figures, nothing recomputed", async () => {
    // inconsistent on purpose: Δ and % are not thuc_te − hien_tai; the screen must print the payload's
    const frozen = {
      metrics: {
        profit: { thuc_te: 2_100_000, hien_tai: 1_900_000, delta: 123_456, delta_pct: 7.7, days_measured: 30, days: 30 },
        aov: { thuc_te: 333_333, hien_tai: 300_000, delta: 11, delta_pct: 1.1, days_measured: 30, days: 30 },
      },
      days_measured: 30, days: 30, label: "Đã đo 30/30 ngày", final: true, verdict: { key: "trong_khoang", label: "Trong khoảng" },
    };
    const card = measure({ card_id: "fz", done: true, verdict: "trong_khoang", frozen: true, state: "closed", closed_at: "2026-11-20T00:00:00Z", data_days_measured: 15, actual: frozen, label: "Đã đo 30/30 ngày" });
    renderReco(<DoLuongView />, fakeReco({ measurements: meas([card]) }));
    const row = await screen.findByTestId("sd-dl-fz");
    expect(row.getAttribute("data-frozen")).toBe("true");
    expect(within(screen.getByTestId("sd-dl-closed")).getByTestId("sd-dl-fz")).toBe(row);
    expect(screen.getByTestId("sd-dl-ac-fz-profit")).toHaveTextContent("Thực tế: 2,100,000 đ · hiện tại: 1,900,000 đ · +123,456 đ (+7.7 %)");
    expect(screen.getByTestId("sd-dl-ac-fz-aov")).toHaveTextContent("Thực tế: 333,333 đ · hiện tại: 300,000 đ · +11 đ (+1.1 %)");
    expect(screen.getByTestId("sd-dl-ac-fz-label")).toHaveTextContent("Đã đo 30/30 ngày");
    // the progress bar keeps its own percent (data days ÷ window)
    expect((row.querySelector(".sd-dl-bar__fill") as HTMLElement).style.width).toBe("50%");
  });
});

describe("Thực hiện · dự kiến", () => {
  it("a card with a forecast shows the amounts and one Số liệu đến dd/mm for the list", async () => {
    const forecast = { data_through: "2026-11-18", metrics: { profit: { hien_tai: 162572, du_kien: 153500, delta: -9072, delta_pct: -5.6, days: 14 } } };
    renderReco(<ThucHienView />, fakeReco({ execution: states([exec({ card_id: "f", forecast, data_through: "2026-11-18" }), exec({ card_id: "g" })]) }));
    expect(await screen.findByTestId("sd-th-fc-f-profit")).toHaveTextContent("Lợi nhuận đóng góp dự kiến (14 ngày): 153,500 đ");
    expect(screen.getByTestId("sd-th-fc-f-profit-sub")).toHaveTextContent("hiện tại: 162,572 đ · −9,072 đ (−5.6 %)");
    expect(screen.getByTestId("sd-th-through")).toHaveTextContent("Số liệu đến 18/11");
    expect(screen.queryByTestId("sd-th-fc-g")).toBeNull();
  });
});

describe("Đối chiếu ngay", () => {
  const line = (over: Partial<ExecutionStates["connector"]>): ExecutionStates => ({ ...states([]), connector: { ...states([]).connector, ...over } });

  it("R7: one update line when the newest Connector is below Juli's minimum; none otherwise", async () => {
    const old = renderReco(<ThucHienView />, fakeReco({ execution: line({ upgrade_required: true, min_version: "0.3.25" }) }));
    expect(await screen.findByTestId("sd-th-bar-upgrade")).toHaveTextContent(/^Cập nhật Juli Connector lên 0.3.25$/);
    old.unmount();
    renderReco(<ThucHienView />, fakeReco({ execution: line({ upgrade_required: false, min_version: "0.3.25" }) }));
    await screen.findByTestId("sd-th-bar");
    expect(screen.queryByTestId("sd-th-bar-upgrade")).toBeNull();
  });

  it("0.3.22: a login block on Phân tích bán hàng is one short line in the bar; none, no line", async () => {
    const blocks = [{ section: "phan_tich_ban_hang", reason: "login", readers: ["shop_totals", "traffic"] }];
    const one = renderReco(<ThucHienView />, fakeReco({ execution: line({ reader_blocks: blocks }) }));
    expect(await screen.findByTestId("sd-th-bar-block")).toHaveTextContent(/^Đăng nhập lại Phân tích bán hàng$/);
    one.unmount();
    renderReco(<ThucHienView />, fakeReco({ execution: line({ reader_blocks: [] }) }));
    await screen.findByTestId("sd-th-bar");
    expect(screen.queryByTestId("sd-th-bar-block")).toBeNull();
    expect(readerBlockText(undefined)).toBeNull();
    expect(
      readerBlockText([
        { section: "phan_tich_ban_hang", reason: "login", readers: ["traffic"] },
        { section: "seller_centre", reason: "captcha", readers: ["health"] },
      ]),
    ).toBe("Đăng nhập lại Phân tích bán hàng · Xác minh lại Seller Centre");
  });

  it("traffic_check reads \"Shopee tạm chặn\" with no section", async () => {
    const blocks = [{ section: "seller_centre", reason: "traffic_check", readers: ["orders"] }];
    renderReco(<ThucHienView />, fakeReco({ execution: line({ reader_blocks: blocks }) }));
    expect(await screen.findByTestId("sd-th-bar-block")).toHaveTextContent(/^Shopee tạm chặn$/);
    expect(readerBlockText([{ section: "phan_tich_ban_hang", reason: "traffic_check", readers: [] }])).toBe("Shopee tạm chặn");
  });

  it("traffic_check with until reads \"Shopee tạm chặn — Juli dừng đến HH:mm\" in GMT+7", () => {
    expect(
      readerBlockText([{ section: "seller_centre", reason: "traffic_check", readers: [], until: "2026-11-19T11:05:00.000Z" }]),
    ).toBe("Shopee tạm chặn — Juli dừng đến 18:05");
    expect(
      readerBlockText([{ section: "seller_centre", reason: "traffic_check", readers: [], until: "not a time" }]),
    ).toBe("Shopee tạm chặn");
  });

  it("password_recheck reads \"Xác nhận mật khẩu\" + the section; login and captcha unchanged", async () => {
    const blocks = [{ section: "phan_tich_ban_hang", reason: "password_recheck", readers: ["shop_totals"] }];
    renderReco(<ThucHienView />, fakeReco({ execution: line({ reader_blocks: blocks }) }));
    expect(await screen.findByTestId("sd-th-bar-block")).toHaveTextContent(/^Xác nhận mật khẩu Phân tích bán hàng$/);
    expect(readerBlockText([{ section: "other", reason: "password_recheck", readers: [] }])).toBe("Xác nhận mật khẩu Seller Centre");
    expect(
      readerBlockText([
        { section: "phan_tich_ban_hang", reason: "login", readers: [] },
        { section: "phan_tich_ban_hang", reason: "captcha", readers: [] },
      ]),
    ).toBe("Đăng nhập lại Phân tích bán hàng · Xác minh lại Phân tích bán hàng");
  });

  it("no_permission (Connector 0.3.26) reads \"Cần quyền Tài chính Seller Centre\"", async () => {
    const blocks = [{ section: "seller_centre", reason: "no_permission", readers: ["order_income"] }];
    renderReco(<ThucHienView />, fakeReco({ execution: line({ reader_blocks: blocks }) }));
    expect(await screen.findByTestId("sd-th-bar-block")).toHaveTextContent(/^Cần quyền Tài chính Seller Centre$/);
  });

  it("asks the Connector through the host API and reloads", async () => {
    const reco = fakeReco({ execution: line({}) });
    renderReco(<ThucHienView />, reco);
    fireEvent.click(await screen.findByRole("button", { name: "Đối chiếu ngay" }));
    await waitFor(() => expect(reco.calls.some((c) => c.name === "reconcile")).toBe(true));
    await waitFor(() => expect(reco.calls.filter((c) => c.name === "executionStates").length).toBe(2));
  });

  it("is disabled when the Connector is not connected or a command is pending, and hidden on a read-only host", async () => {
    const off = renderReco(<ThucHienView />, fakeReco({ execution: line({ connected: false }) }));
    expect(await screen.findByRole("button", { name: "Đối chiếu ngay" })).toBeDisabled();
    off.unmount();
    const pending = renderReco(<ThucHienView />, fakeReco({ execution: line({ reconcile_pending: true }) }));
    expect(await screen.findByRole("button", { name: "Đối chiếu ngay" })).toBeDisabled();
    pending.unmount();
    renderReco(<ThucHienView />, fakeReco({ execution: line({}) }), { readOnly: true });
    await screen.findByTestId("sd-th-bar");
    expect(screen.queryByRole("button", { name: "Đối chiếu ngay" })).toBeNull();
  });
});

describe("live 2026-12-29: the product list cached by Đề xuất", () => {
  // decisions-view caches the product ARRAY under `${shopKey}|products`; these tabs keep a Map of names
  afterEach(() => clearAllCaches());

  it("Đo lường opened after Đề xuất renders, with the product's name", async () => {
    const m = meas([measure({ card_id: "run" })]);
    writeCached("shop-1|products", [{ id: "P1", name: "Găng tay sinh học" }]);
    writeCached("shop-1|do-luong", m); // the tab's cards are on hand at the first render (prefetch)
    renderReco(<DoLuongView />, fakeReco({ measurements: m }));
    expect(await screen.findByTestId("sd-dl-run")).toBeInTheDocument();
  });

  it("Thực hiện opened after Đề xuất renders", async () => {
    const e = states([exec({})]);
    writeCached("shop-1|products", [{ id: "P1", name: "Găng tay sinh học" }]);
    writeCached("shop-1|thuc-hien|0", e);
    renderReco(<ThucHienView />, fakeReco({ execution: e }));
    expect(await screen.findByTestId("sd-th-bar")).toBeInTheDocument();
  });
});
