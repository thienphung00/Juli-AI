import { fireEvent, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { adsCard, detailOf, versionedVoucher, fakeReco, promotionCard, resultBlockOf, optionResultOf, summaryOf, versionOf, voucherCard } from "../../../lib/shopee-decisions/__tests__/fixtures";
import { currentRoasOf, groupText, kindLabel, purposeOf, stepHasValue } from "../../../lib/shopee-decisions/model";
import type { Card, CardList, CardResultBlock, CardSummary } from "../../../lib/shopee-decisions/types";
import { cardOfVersion, versionTable } from "../../../lib/shopee-decisions/versions";
import { CardPage } from "../card-page";
import { DecisionsView } from "../decisions-view";
import { DoLuongView } from "../do-luong";
import { ThucHienView } from "../thuc-hien";
import { VersionsTable } from "../versions";
import { params, renderReco } from "./harness";

const list = (cards: CardSummary[]): CardList => ({ platform: "shopee", xep_theo: "diem", queue: "all", cards, counts: { family: {}, section: {}, total: cards.length } });

const priced = (): CardResultBlock => resultBlockOf(optionResultOf({ profit: 57000, low: -43000, high: 237000, gmv: 600000, orders: 2, cost: 63000, breakEven: 3, marginBefore: 26.9, marginAfter: 25.6 }));
/** Partly priced: GMV and cost exist, the profit waits for giá vốn (payload shape of `result_store.block_of` + `reasons.py`). */
const partly = (): CardResultBlock => {
  const r = priced();
  return { ...r, reason: "profit_cost_missing", own: { ...r.own!, delta: { ...r.own!.delta!, profit: { p10: null, p50: null, p90: null } } }, option: { ...r.option!, reason_code: "profit_cost_missing" } };
};
/** Unpriced: not estimable, but the cost is still there. */
const unpriced = (): CardResultBlock => ({ ...priced(), estimable: false, not_estimable: true, reason: "profit_cost_missing", own: { days: 30, dates: null, cost_total: 63000, delta: null }, option: { ...priced().option!, estimable: false, reason_code: "profit_cost_missing" } });

function cols(card: Card, results: CardResultBlock[], noFive = true) {
  const versions = results.map((r, i) => versionOf(card, i + 1, `V${i + 1}`, { result: r, five_numbers: noFive ? null : card.five_numbers }));
  return { versions, rows: versionTable(card, versions) };
}
const cell = (rows: ReturnType<typeof versionTable>, key: string, i: number) => rows.find((r) => r.key === key)!.cells[i]!;

describe("B2a · every version shows the figures the API returned (no whole-card 'Không tính được')", () => {
  const card = voucherCard();
  it("priced, partly priced and unpriced versions without five_numbers", () => {
    const { rows } = cols(card, [priced(), partly(), unpriced()]);
    expect(cell(rows, "gmv", 0).v).toMatch(/\d/);
    expect(cell(rows, "exp", 0).v).toMatch(/\d/);
    // partly: GMV figure kept, profit is "—" on that figure only, with the giá vốn action
    expect(cell(rows, "gmv", 1).v).toMatch(/\d/);
    expect(cell(rows, "exp", 1).v).toBe("—");
    expect(cell(rows, "exp", 1).action).toBe("cost");
    expect(cell(rows, "gmv", 1).action).toBeUndefined();
    // unpriced: both "—" with the action, cost still shown
    expect(cell(rows, "gmv", 2).v).toBe("—");
    expect(cell(rows, "gmv", 2).action).toBe("cost");
    expect(cell(rows, "chi", 2).v).toMatch(/63,000/);
    for (const r of rows) for (const c of r.cells) expect(c.v).not.toBe("Không tính được");
  });

  it("the table renders the 'Nhập giá vốn' link in the figure's cell", () => {
    const { versions } = cols(card, [partly()]);
    renderReco(<VersionsTable card={card} locked={false} onPick={() => undefined} sel={0} todayText="" versions={versions} />, fakeReco());
    const profit = screen.getByTestId("sv-exp-1");
    expect(within(profit).getByRole("link", { name: /Nhập giá vốn/ }).getAttribute("href")).toContain("/settings?");
    expect(within(screen.getByTestId("sv-gmv-1")).queryByRole("link")).toBeNull();
  });

  it("a refused version is the only column that stays 'Không tính được'", () => {
    const versions = [versionOf(card, 1, "V1", { result: priced() }), versionOf(card, 2, "V2", { status: "refused" })];
    const rows = versionTable(card, versions);
    expect(cell(rows, "gmv", 1).v).toBe("Không tính được");
  });
});

describe("B2d · a version without five_numbers is still that version", () => {
  it("cardOfVersion carries the version's own inputs (what-if opens at V1)", () => {
    const card = voucherCard({ inputs: { roas_target: 5.2 } });
    const v = versionOf(card, 1, "V1", { inputs: { roas_target: 5 }, five_numbers: null });
    expect(cardOfVersion(card, v).inputs["roas_target"]).toBe(5);
  });
});

describe("B2b / B4 · every card of a product is listed, none filtered", () => {
  it("two cards of one product, a refused one and an unpriced one all render", async () => {
    const a = summaryOf({ ...voucherCard(), id: "c-a", code: "JC-1" }, { id: "c-a", code: "JC-1", product_queue: 1 });
    const b = summaryOf({ ...promotionCard(), id: "c-b", code: "JC-2" }, { id: "c-b", code: "JC-2", product_queue: 2 });
    const c = summaryOf({ ...adsCard(), id: "c-c", code: "JC-3" }, { id: "c-c", code: "JC-3", product_queue: 3, predicted_summary: { ...a.predicted_summary, not_estimable: true } });
    const d = summaryOf({ ...promotionCard(), id: "c-d", code: "JC-4" }, { id: "c-d", code: "JC-4", product_queue: 4, versions: [{ ...a.versions![0]!, status: "refused" }] });
    const reco = fakeReco({ list: list([a, b, c, d]) });
    renderReco(<DecisionsView params={params()} />, reco);
    await screen.findByTestId("sq-card-c-a");
    for (const id of ["c-b", "c-c", "c-d"]) expect(screen.getByTestId(`sq-card-${id}`)).toBeInTheDocument();
    expect(reco.calls.find((x) => x.name === "list")!.args[0]).toMatchObject({ queue: "all" });
  });

  it("a card without a profit but with a giá vốn reason names the missing input", async () => {
    const s = summaryOf(voucherCard(), { forecast: { reason_code: "profit_cost_missing", reason_text: "Chưa tính được lợi nhuận: sản phẩm chưa có giá vốn.", metrics: { profit: { hien_tai: null, du_kien: null, delta: null, delta_pct: null }, gmv: { hien_tai: 1000000, du_kien: 1100000, delta: 100000, delta_pct: 10 } } } });
    renderReco(<DecisionsView params={params()} />, fakeReco({ list: list([s]) }));
    const row = await screen.findByTestId("sq-card-card-voucher");
    expect(within(row).getByTestId("dx-fc-gmv-value")).toHaveTextContent("1,100,000 đ");
    expect(within(row).getByTestId("dx-fc-profit-value")).toHaveTextContent("—");
    expect(within(row).getByRole("link", { name: /Nhập giá vốn/ })).toBeInTheDocument();
  });
});

describe("B2e · one kind label end to end", () => {
  it("Mua Kèm Deal Sốc reads the same in Đề xuất, Thực hiện and Đo lường", () => {
    const row = { family_label: "Combo Khuyến Mãi", change_kind: "add_on" };
    expect(groupText(row)).toBe("Combo Khuyến Mãi · Mua Kèm Deal Sốc");
    // a kind whose label equals the family says it once
    expect(groupText({ family_label: "Combo Khuyến Mãi", change_kind: "bundle_deal" })).toBe("Combo Khuyến Mãi");
  });
});

describe("B2c · DVHT purpose card", () => {
  const purpose = (inputs: Record<string, unknown>): Card => ({ ...adsCard(), change_kind: "ads_purpose", inputs, execution_sheet: { ...adsCard().execution_sheet, steps: [{ order: 1, field: "Đặt mục đích chiến dịch", before: null, after: null, copy: null }] } });
  it("reads the objective from the payload; none -> nothing false", () => {
    expect(purposeOf(purpose({ purpose: "chuyen_doi" }))).toBe("Chuyển đổi");
    expect(purposeOf(purpose({}))).toBeNull();
  });
  it.each([["hien_thi", "Lượt hiển thị"], ["luot_vao_shop", "Lượt vào shop"], ["chuyen_doi", "Chuyển đổi"], ["ra_mat", "Ra mắt"]])("the backend purpose code %s reads %s", (code, label) => {
    expect(purposeOf(purpose({ purpose: code }))).toBe(label);
  });
  it("an unknown purpose code stays blank, never the raw code", () => {
    expect(purposeOf(purpose({ purpose: "made_up_code" }))).toBeNull();
    expect(stepHasValue({ before: null, after: null })).toBe(false);
  });
  it("the card page shows the objective, and no '— → —'", async () => {
    const card = purpose({ purpose: "chuyen_doi" });
    renderReco(<CardPage from={null} id="card-ads" />, fakeReco({ detail: detailOf(card) }));
    expect((await screen.findByTestId("sd-purpose")).textContent).toContain("Chuyển đổi");
    expect(screen.getByTestId("sd-changes").textContent).not.toContain("— → —");
  });
  it("a card with no objective in the payload says nothing about it", async () => {
    renderReco(<CardPage from={null} id="card-ads" />, fakeReco({ detail: detailOf(purpose({})) }));
    await screen.findByTestId("sd-changes");
    expect(screen.queryByTestId("sd-purpose")).toBeNull();
    expect(screen.getByTestId("sd-changes").textContent).not.toContain("— → —");
  });
});

describe("B2d · current ROAS and the cover image", () => {
  const roas = (): Card => ({ ...adsCard(), change_kind: "ads_roas_target", inputs: { roas_target: 5 }, certain: { label: "x", roas_direct: 4.2 } });
  it("the ROAS card shows the campaign's current ROAS from the payload", async () => {
    expect(currentRoasOf(roas())).toBe(4.2);
    renderReco(<CardPage from={null} id="card-ads" />, fakeReco({ detail: detailOf(roas()) }));
    expect((await screen.findByTestId("sd-roas-now")).textContent).toContain("4.20");
  });
  it("the Ảnh bìa step draws the image for a sample path, never the raw path", async () => {
    const card: Card = { ...voucherCard(), change_kind: "cover_image", family: "listing", family_label: "Listing", execution_sheet: { ...voucherCard().execution_sheet, steps: [{ order: 1, field: "Ảnh bìa", before: "/sample-shop/hn-hdt.svg", after: "Ảnh nền trắng", copy: null }] } };
    renderReco(<CardPage from={null} id="card-voucher" />, fakeReco({ detail: detailOf(card) }));
    const box = await screen.findByTestId("sd-changes");
    expect(box.querySelector("img")?.getAttribute("src")).toBe("/sample-shop/hn-hdt.svg");
    expect(box.textContent).not.toContain("/sample-shop/");
  });
});

describe("B2d · the what-if opens at the version you picked", () => {
  it("coming from V2, choosing V1 shows V1's own value, not the card's", async () => {
    const card = versionedVoucher();
    const v1 = card.versions![0]!.inputs["min_spend"] as number;
    const v3 = card.versions![1]!.inputs["min_spend"] as number;
    expect(v1).not.toBe(v3);
    renderReco(<CardPage from={null} id="card-voucher" />, fakeReco({ detail: detailOf(card, { code: "JC-2611-0007" }) }));
    fireEvent.click(await screen.findByTestId("sv-ver-2"));
    expect((screen.getByLabelText("Giá trị đơn hàng tối thiểu") as HTMLInputElement).value).toBe(String(v3));
    fireEvent.click(screen.getByTestId("sv-ver-1"));
    expect(screen.getByText("Phép thử “nếu đổi” cho V1")).toBeInTheDocument();
    expect((screen.getByLabelText("Giá trị đơn hàng tối thiểu") as HTMLInputElement).value).toBe(String(v1));
  });
});

describe("B2e · the rendered Thực hiện and Đo lường rows carry the same group · kind label", () => {
  const label = "Combo Khuyến Mãi · Mua Kèm Deal Sốc";
  it("Thực hiện", async () => {
    const exec = { card_id: "d1", code: "JC-2611-0001", title: "Mua Kèm Deal Sốc", family: "promotion", family_label: "Combo Khuyến Mãi", change_kind: "add_on", product_id: "P1", state: "cho_dien", completed: 1, bad: null, fields: { filled: 0, total: 1 }, jobs: { total: 1, filled: 0, saved: 0, failed: 0 }, noun: "deal", not_seen: false, mismatch: null, executed_at: null, verified_at: null, measure_start: null, measure_days: null, open_job: null } as never;
    renderReco(<ThucHienView />, fakeReco({ execution: { platform: "shopee", connector: { version: "0.3.18", last_check_at: "2026-11-13T09:05:00", connected: true, seller_centre_open: true }, cards: [exec], counts: {} } as never }));
    expect((await screen.findByTestId("sd-th-d1")).textContent).toContain(label);
  });
  it("Đo lường", async () => {
    const m = { card_id: "d1", code: null, title: "Mua Kèm Deal Sốc", family: "promotion", family_label: "Combo Khuyến Mãi", change_kind: "add_on", product_id: "P1", started: "2026-10-20", ends: "2026-11-19", days: 30, days_measured: 9, done: false, verdict: "dang_do", impact_pct: null, lift: { p10: 0.05, p50: 0.1, p90: 0.15 }, actual: null, metrics: [], partial: false, label: null } as never;
    renderReco(<DoLuongView />, fakeReco({ measurements: { platform: "shopee", cards: [m] } as never }));
    expect((await screen.findByTestId("sd-dl-d1")).textContent).toContain(label);
  });
});

describe("Seller Centre names (owner 2026-12-09) · kindLabel never returns an empty string", () => {
  it.each([
    ["min_spend_voucher", "Mã Giảm Giá · đơn tối thiểu"],
    ["review_voucher", "Mã Giảm Giá · không đơn tối thiểu"],
    ["product_discount", "Chương Trình Của Shop"],
    ["ads_roas_target", "Dịch vụ hiển thị · Mục tiêu ROAS"],
    ["price_display", "Ghi đơn giá trên ảnh bìa"],
    ["voucher_cap", "Mức giảm tối đa"],
    ["ads_purpose", "Đặt mục đích chiến dịch"],
    ["ads_keywords", "Từ khoá và giá thầu quảng cáo"],
    ["ads_new_campaign", "Chiến dịch quảng cáo mới"],
    ["ads_add_product", "Thêm sản phẩm vào chiến dịch nhóm"],
    ["program_registration", "Đăng ký chương trình Shopee"],
    ["variation_restructure", "Gom lại phân loại"],
    ["listing_relist", "Đưa sản phẩm trở lại (nhập hàng)"],
    ["keyword", "Đổi từ khoá Chính"],
    ["listing_combo", "Listing combo mới"],
    ["mega_sale", "Mega sale"],
  ])("%s reads %s", (kind, label) => {
    expect(kindLabel({ change_kind: kind })).toBe(label);
  });
});
