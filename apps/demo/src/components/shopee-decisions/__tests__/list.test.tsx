import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { DecisionsView, findingOf } from "../decisions-view";
import { fakePlan } from "../../../lib/shopee-decisions/__tests__/plan-fixtures";
import { adsCard, fakeReco, megaCard, promotionCard, summaryOf, versionedVoucher, voucherCard } from "../../../lib/shopee-decisions/__tests__/fixtures";
import type { CardList, CardSummary } from "../../../lib/shopee-decisions/types";
import { params, renderReco } from "./harness";

function list(cards: CardSummary[]): CardList {
  return { platform: "shopee", xep_theo: "diem", queue: "all", cards, counts: { family: {}, section: {}, total: cards.length } };
}

/** Product BEP-S5 has three open cards (voucher #1, ads #2, promotion #3); X-1 has one. */
function queueCards(): CardSummary[] {
  const top = summaryOf(versionedVoucher(), { code: "JC-2611-0007", product_queue: 1 });
  const second = summaryOf({ ...adsCard(), code: "JC-2611-0009", product_queue: 2 }, { code: "JC-2611-0009", product_queue: 2 });
  const third = summaryOf({ ...promotionCard(), code: "JC-2611-0012", product_queue: 3 }, { code: "JC-2611-0012", product_queue: 3 });
  const other = summaryOf({ ...promotionCard(), id: "card-other", scope: { level: "item", product_ids: ["X-1"], sku_ids: [], campaign_key: null }, code: "JC-2611-0003", product_queue: 1 }, { id: "card-other", code: "JC-2611-0003", product_queue: 1, title: "Khuyến mãi 10% → 12%" });
  return [top, second, third, other];
}

describe("Quyết định · Shopee · Đề xuất › Thẻ (P100)", () => {
  it("while the board loads no tab shows a count and the heading is not '0 thẻ'", async () => {
    const reco = fakeReco();
    const never = new Promise<CardList>(() => undefined);
    renderReco(<DecisionsView params={params("tab=thuc-hien")} />, { ...reco, list: () => never, executionStates: () => new Promise(() => undefined) });
    const tabs = await screen.findByTestId("sd-tabs");
    expect(tabs).not.toHaveTextContent(/\d/);
    expect(screen.getByTestId("sd-h1")).toHaveTextContent("Đang tải");
    expect(screen.getByTestId("sd-h1")).not.toHaveTextContent("0 thẻ");
  });

  it("one card, one amount: dự kiến with hiện tại and the change; never a range; not estimable says so with Chi phí", async () => {
    const ok = summaryOf(voucherCard(), {
      cost: 63000,
      data_through: "2026-11-18",
      forecast: {
        data_through: "2026-11-18",
        metrics: {
          profit: { hien_tai: 162572, du_kien: 153500, delta: -9072, delta_pct: -5.6, low: 100000, high: 200000, days: 30 },
          gmv: { hien_tai: 1000000, du_kien: 1100000, delta: 100000, delta_pct: 10, days: 30 },
          orders: { hien_tai: 10, du_kien: 12, delta: 2, delta_pct: 20, days: 30 },
          aov: { hien_tai: 100000, du_kien: 91667, delta: -8333, delta_pct: -8.3, days: 30 },
        },
      },
      predicted_summary: { dgmv: { p10: 100000, p50: 600000, p90: 900000 }, dprofit: { p10: -42000, p50: 60000, p90: 240000 }, dgmv_month: { p10: 100000, p50: 600000, p90: 900000 }, dprofit_month: { p10: -42000, p50: 60000, p90: 240000 }, label: "Dự kiến", effect_days: 30, not_estimable: false },
    });
    const none = summaryOf({ ...promotionCard(), id: "card-none", scope: { level: "item", product_ids: ["X-9"], sku_ids: [], campaign_key: null } }, {
      id: "card-none",
      cost: 50000,
      forecast: { reason_text: "Chưa có đủ dữ liệu", metrics: { profit: { hien_tai: null, du_kien: null, delta: null, delta_pct: null }, gmv: { hien_tai: null, du_kien: null, delta: null, delta_pct: null } } },
      predicted_summary: { dgmv: { p10: null, p50: null, p90: null }, dprofit: { p10: null, p50: null, p90: null }, dgmv_month: { p10: null, p50: null, p90: null }, dprofit_month: { p10: null, p50: null, p90: null }, label: "Dự kiến", effect_days: null, not_estimable: true, reason: "no_spec", message: "Chưa ước tính được" },
    });
    renderReco(<DecisionsView params={params()} />, fakeReco({ list: list([ok, none]) }));
    const top = await screen.findByTestId("sq-card-card-voucher");
    // forecast grill F4: the likely value (P50) only, no range
    expect(within(top).getByTestId("dx-fc-profit")).toHaveTextContent("Lợi nhuận đóng góp dự kiến (30 ngày): 153,500 đ");
    expect(within(top).getByTestId("dx-fc-profit-sub")).toHaveTextContent("hiện tại: 162,572 đ · −9,072 đ (−5.6 %)");
    // a negative Δ on a positive profit is not a loss: neutral colour, no "Lỗ"
    expect(within(top).getByTestId("dx-fc-profit-value")).not.toHaveClass("sa-tone--down");
    expect(within(top).getByTestId("dx-fc-profit")).not.toHaveTextContent("Lỗ");
    expect(within(top).getByTestId("dx-fc-gmv")).toHaveTextContent("GMV dự kiến: 1,100,000 đ");
    expect(within(top).getByTestId("dx-fc-orders-sub")).toHaveTextContent("hiện tại: 10 đơn · +2 (+20.0 %)");
    expect(within(top).getByTestId("dx-fc-aov")).toHaveTextContent("AOV dự kiến: 91,667 đ");
    expect(top).not.toHaveTextContent("200.000");
    expect(screen.getByTestId("dx-through")).toHaveTextContent("Số liệu đến 18/11");
    const bad = screen.getByTestId("sq-card-card-none");
    // UI grill G11: no estimate -> the metric the card moves, in the number's place
    expect(within(bad).getByTestId("dx-fc-profit-value")).toHaveTextContent("—");
    expect(within(bad).getByTestId("dx-target")).toHaveTextContent(/^Tăng /);
    // B8 B2a: the GMV figure stays on the face; only the unpriced figure is "—"
    expect(within(bad).getByTestId("dx-fc-gmv-value")).toHaveTextContent("—");
    expect(within(bad).getByTestId("dx-cost")).toHaveTextContent("50,000 đ");
  });

  it("one row per card (every card of a product is listed): group · kind, title, product, metric chips, forecast lines, buttons", async () => {
    renderReco(<DecisionsView params={params()} />, fakeReco({ list: list(queueCards()) }));
    const top = await screen.findByTestId("sq-card-card-voucher");
    expect(screen.getByTestId("sq-card-card-ads")).toBeInTheDocument();
    expect(screen.getByTestId("sq-card-card-promo")).toBeInTheDocument();
    expect(screen.getByTestId("sq-card-card-other")).toBeInTheDocument();
    expect(within(top).getByTestId("dx-fc-profit")).toHaveTextContent(/^Lợi nhuận đóng góp dự kiến/);
    expect(within(top).queryByText(/Δ lợi nhuận/)).toBeNull();
    expect(top.querySelectorAll(".jm-chip").length).toBeGreaterThan(0);
    expect(within(top).getByRole("link", { name: "Xem & sửa" })).toHaveAttribute("href", "/decisions?the=card-voucher&from=quyet-dinh");
    expect(within(top).getByRole("link", { name: "So sánh" })).toBeInTheDocument();
    expect(within(top).getByRole("link", { name: "Duyệt" })).toHaveAttribute("href", "/decisions?the=card-voucher&from=quyet-dinh");
    const tabs = screen.getByTestId("sd-tabs");
    expect(within(tabs).getByRole("link", { name: "Đề xuất · 4" })).toBeInTheDocument();
    expect(within(tabs).getByRole("link", { name: /^Thực hiện · / })).toBeInTheDocument();
    expect(screen.getByTestId("sd-h1")).toHaveTextContent(/^4 thẻ$/);
    expect(screen.getByTestId("sq-builder-link")).toHaveAttribute("href", "/decisions?from=quyet-dinh&tu-tao=1");
    expect(document.body.textContent).not.toMatch(/Tiếp theo cho sản phẩm này|ước tính|Dự kiến/);
  });

  it("Duyệt approves a one-version card in place: same approve call as Duyệt V1, then the Thực hiện notice and a reload", async () => {
    const reco = fakeReco({ list: list(queueCards()) });
    renderReco(<DecisionsView params={params()} />, reco);
    const row = await screen.findByTestId("sq-card-card-other");
    expect(within(row).queryByRole("link", { name: "Duyệt" })).toBeNull();
    fireEvent.click(within(row).getByTestId("sq-approve"));
    await waitFor(() => expect(reco.calls.some((c) => c.name === "approve")).toBe(true));
    const call = reco.calls.find((c) => c.name === "approve")!;
    expect(call.args[0]).toBe("card-other");
    expect(call.args[1]).toMatchObject({ chosenVersion: 1, acknowledgeBreaches: false });
    expect(await screen.findByTestId("sq-notice")).toHaveTextContent("Đã duyệt JC-2611-0003 · chuyển sang Thực hiện");
    await waitFor(() => expect(reco.calls.filter((c) => c.name === "list").length).toBeGreaterThan(1));
  });

  it("a card with several versions keeps Duyệt as a link to its version picker; a read-only host keeps the link too", async () => {
    renderReco(<DecisionsView params={params()} />, fakeReco({ list: list(queueCards()) }));
    const multi = await screen.findByTestId("sq-card-card-voucher");
    expect(within(multi).queryByTestId("sq-approve")).toBeNull();
    cleanup();
    renderReco(<DecisionsView params={params()} />, fakeReco({ list: list(queueCards()) }), { readOnly: true });
    const row = await screen.findByTestId("sq-card-card-other");
    expect(within(row).getByRole("link", { name: "Duyệt" })).toBeInTheDocument();
  });

  it("asks the whole queue once (queue=all)", async () => {
    const reco = fakeReco({ list: list(queueCards()) });
    renderReco(<DecisionsView params={params()} />, reco);
    await screen.findByTestId("sq-card-card-voucher");
    expect(reco.calls.find((c) => c.name === "list")!.args[0]).toEqual({ queue: "all" });
  });

  it("the metric of the URL filters the cards and is a pressed chip; the header says which", async () => {
    const cards = queueCards(); // all four summaries carry section "aov"
    cards[3] = { ...cards[3]!, section: "ctr", metric: { ...cards[3]!.metric, critical_kpi: "ctr" } };
    renderReco(<DecisionsView params={params("metric=ctr")} />, fakeReco({ list: list(cards) }));
    await screen.findByTestId("sq-card-card-other");
    expect(screen.queryByTestId("sq-card-card-voucher")).toBeNull();
    expect(screen.getByTestId("sd-h1")).toHaveTextContent(/^1 thẻ cho CTR$/);
    expect(screen.getByTestId("dx-f-all")).toHaveAttribute("href", "/decisions");
    expect(screen.getByTestId("dx-f-ctr").querySelector(".jm-chip--on")).not.toBeNull();
  });

  it("the product of the URL filters the cards; the select lists the products", async () => {
    renderReco(<DecisionsView params={params("product=X-1")} />, fakeReco({ list: list(queueCards()) }));
    await screen.findByTestId("sq-card-card-other");
    expect(screen.queryByTestId("sq-card-card-voucher")).toBeNull();
    expect((screen.getByTestId("dx-product") as HTMLSelectElement).value).toBe("X-1");
  });

  it("Chi phí shows only when the card costs", async () => {
    const cards = queueCards();
    cards[0] = { ...cards[0]!, cost: 120000 };
    renderReco(<DecisionsView params={params()} />, fakeReco({ list: list(cards) }));
    await screen.findByTestId("sq-card-card-voucher");
    expect(within(screen.getByTestId("sq-card-card-voucher")).getByTestId("dx-cost")).toHaveTextContent("Chi phí: 120,000 đ");
    expect(within(screen.getByTestId("sq-card-card-other")).queryByTestId("dx-cost")).toBeNull();
  });

  it("the sub-tabs route by ?tab (the old dang-thuc-hien too) and the old ?ke-hoach=1 opens Kế hoạch nháp", async () => {
    const reco = () => fakeReco({ list: list(queueCards()) });
    const first = renderReco(<DecisionsView params={params("tab=thuc-hien")} />, reco());
    expect(await screen.findByText("QUYẾT ĐỊNH · THỰC HIỆN")).toBeInTheDocument();
    first.unmount();
    const second = renderReco(<DecisionsView params={params("tab=dang-thuc-hien")} />, reco());
    expect(await screen.findByText("QUYẾT ĐỊNH · THỰC HIỆN")).toBeInTheDocument();
    second.unmount();
    const third = renderReco(<DecisionsView params={params("tab=do-luong")} />, reco());
    expect(await screen.findByText("QUYẾT ĐỊNH · ĐO LƯỜNG")).toBeInTheDocument();
    third.unmount();
    renderReco(<DecisionsView params={params("ke-hoach=1")} />, reco(), { plan: { api: fakePlan() } });
    expect(await screen.findByText("QUYẾT ĐỊNH · ĐỀ XUẤT · KẾ HOẠCH NHÁP")).toBeInTheDocument();
  });

  it("marks the card that needs attention", async () => {
    const cards = queueCards();
    cards[0] = { ...cards[0]!, stale: true, floor_ok: false };
    renderReco(<DecisionsView params={params()} />, fakeReco({ list: list(cards) }));
    const top = await screen.findByTestId("sq-card-card-voucher");
    expect(within(top).getByText("Đang cập nhật")).toBeInTheDocument();
    expect(within(top).getByText("Chạm giá sàn")).toBeInTheDocument();
  });

  it("a card with no product stands alone", async () => {
    const mega = summaryOf(megaCard(), { product_id: null, product_queue: null });
    renderReco(<DecisionsView params={params()} />, fakeReco({ list: list([...queueCards(), mega]) }));
    await screen.findByTestId("sq-card-card-mega");
    expect(screen.getAllByTestId(/^sq-card-/)).toHaveLength(5);
  });

  it("Thực hiện and Đo lường render their own views (P100)", async () => {
    renderReco(<DecisionsView params={params("tab=thuc-hien")} />, fakeReco({ list: list(queueCards()) }));
    expect(await screen.findByTestId("sd-thuc-hien")).toBeInTheDocument();
    expect(screen.queryByTestId("sq-card-card-voucher")).toBeNull();
    cleanup();
    renderReco(<DecisionsView params={params("tab=do-luong")} />, fakeReco({ list: list(queueCards()) }));
    expect(await screen.findByTestId("sd-do-luong")).toBeInTheDocument();
  });

  it("the Thực hiện heading and tab count are the rows that tab lists, not the list queue", async () => {
    const row = (id: string, state: "cho_dien" | "khop") => ({
      card_id: id, code: `JC-${id}`, title: "Tiêu đề", family: "listing" as const, family_label: "Listing · Tiêu đề", change_kind: "title", product_id: "P1", state, completed: 1, bad: null,
      fields: { filled: 0, total: 1 }, jobs: { total: 1, filled: 0, saved: 0, failed: 0 }, noun: "tiêu đề", not_seen: false, mismatch: null, executed_at: null, verified_at: null, measure_start: null, measure_days: null, open_job: null,
    });
    const execution = { platform: "shopee" as const, connector: { version: null, last_check_at: null, connected: false, seller_centre_open: null }, cards: [row("a", "cho_dien"), row("b", "khop")], counts: {} };
    renderReco(<DecisionsView params={params("tab=thuc-hien")} />, fakeReco({ list: list([]), execution }));
    expect(await screen.findAllByTestId(/^sd-th-(a|b)$/)).toHaveLength(2);
    await waitFor(() => expect(screen.getByRole("heading", { name: "2 thẻ" })).toBeInTheDocument());
    expect(within(screen.getByRole("navigation", { name: /./ })).getByRole("link", { name: "Thực hiện · 2" })).toBeInTheDocument();
  });

  it("a refusal is a state of its own, not an empty list", async () => {
    const err = Object.assign(new Error("x"), { status: 409, code: "not_a_shopee_shop" });
    const { ShopeeApiError } = await import("../../../lib/shopee-analytics/client");
    renderReco(<DecisionsView params={params()} />, fakeReco({}, { list: new ShopeeApiError(err.status, err.code, "x") }));
    expect(await screen.findByTestId("sd-refusal-not-shopee")).toBeInTheDocument();
  });

  it("Xem như shop: reads, no builder link, the plan button is disabled", async () => {
    renderReco(<DecisionsView params={params()} />, fakeReco({ list: list(queueCards()) }), { readOnly: true, plan: { api: fakePlan() } });
    const other = await screen.findByTestId("sq-card-card-other");
    expect(within(other).getByRole("button", { name: "Thêm vào kế hoạch" })).toBeDisabled();
    expect(screen.queryByTestId("sq-builder-link")).toBeNull();
  });

  it("the plan button and tab only show when the host has a plan; the tab counts the draft's cards", async () => {
    const first = renderReco(<DecisionsView params={params()} />, fakeReco({ list: list(queueCards()) }));
    await screen.findByTestId("sq-card-card-voucher");
    expect(screen.queryByTestId("sq-plan")).toBeNull();
    expect(screen.queryByTestId("sq-plan-link")).toBeNull();
    first.unmount();
    renderReco(<DecisionsView params={params()} />, fakeReco({ list: list(queueCards()) }), { plan: { api: fakePlan() } });
    expect((await screen.findAllByTestId("sq-plan")).length).toBeGreaterThan(0);
    await waitFor(() => expect(screen.getByTestId("sq-plan-link")).toHaveTextContent("Kế hoạch nháp · 3"));
  });

  it("Thêm vào kế hoạch puts V1 in the plan; a card already in the plan says so and offers Bỏ khỏi kế hoạch", async () => {
    const plan = fakePlan();
    renderReco(<DecisionsView params={params()} />, fakeReco({ list: list(queueCards()) }), { plan: { api: plan } });
    const top = await screen.findByTestId("sq-card-card-voucher");
    expect(within(top).getByText("Trong kế hoạch nháp")).toBeInTheDocument();
    fireEvent.click(within(top).getByRole("button", { name: "Bỏ khỏi kế hoạch" }));
    await waitFor(() => expect(plan.calls.some((c) => c.name === "remove")).toBe(true));
    expect(plan.calls.find((c) => c.name === "remove")!.args).toEqual(["card-voucher"]);
    const other = await screen.findByTestId("sq-card-card-other");
    fireEvent.click(within(other).getByRole("button", { name: "Thêm vào kế hoạch" }));
    await waitFor(() => expect(plan.calls.some((c) => c.name === "add")).toBe(true));
    expect(plan.calls.find((c) => c.name === "add")!.args).toEqual(["card-other", null, false]);
  });
});

describe("Đề xuất heading", () => {
  it("names the count and the metric only; the amounts live on the cards", () => {
    const [top] = queueCards();
    expect(findingOf([top!], null)).toBe("1 thẻ");
    expect(findingOf([top!], "ctr")).toBe("1 thẻ cho CTR");
    expect(findingOf([], null)).toBe("Chưa có thẻ nào");
  });
});
