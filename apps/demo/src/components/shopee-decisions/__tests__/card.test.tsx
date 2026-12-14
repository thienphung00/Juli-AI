import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ShopeeApiError } from "../../../lib/shopee-analytics/client";
import { ABSOLUTE_BREACH, OPERATING_BREACH, breachedVoucherCard, detailOf, fakeReco, pauseCard, promotionCard, voucherCard, voucherCardB, adsCard } from "../../../lib/shopee-decisions/__tests__/fixtures";
import { CardPage } from "../card-page";
import { renderReco } from "./harness";

const slider = (name: string) => screen.getByRole("slider", { name }) as HTMLInputElement;

describe("thẻ voucher · phép thử 'nếu đổi'", () => {
  it("Kết quả shows the stored result as Tự tạo does: Lợi nhuận / GMV / đơn / AOV dự kiến với hiện tại, Chi phí, ROI, biên, hoà vốn", async () => {
    renderReco(<CardPage from={null} id="card-voucher" />, fakeReco());
    const block = await screen.findByTestId("sd-result-card");
    expect(screen.queryByTestId("sd-numbers")).toBeNull();
    expect(block).not.toHaveTextContent("chắc chắn");
    expect(block).not.toHaveTextContent("5 con số chính");
    expect(within(block).getByTestId("p3-fc-profit")).toHaveTextContent("Lợi nhuận đóng góp dự kiến (30 ngày): 1,402,000 đ");
    expect(within(block).getByTestId("p3-fc-profit-sub")).toHaveTextContent("hiện tại: 1,345,000 đ · +57,000 đ (+4.2 %)");
    expect(within(block).getByTestId("p3-fc-gmv")).toHaveTextContent("GMV dự kiến: 7,830,000 đ");
    expect(within(block).getByTestId("p3-fc-orders")).toHaveTextContent("Đơn dự kiến: 32 đơn");
    expect(within(block).getByTestId("p3-fc-orders-sub")).toHaveTextContent("hiện tại: 30 đơn · +2 (+6.7 %)");
    expect(within(block).getByTestId("p3-fc-aov")).toHaveTextContent("AOV dự kiến:");
    expect(block).not.toHaveTextContent("Δ lợi nhuận");
    expect(within(block).getByTestId("p3-row-cost")).toHaveTextContent("63,000 đ");
    expect(within(block).getByTestId("p3-row-roi")).toHaveTextContent("9.5");
    expect(within(block).getByTestId("p3-row-margin")).toHaveTextContent("26.9 % → 25.6 %");
    expect(within(block).getByTestId("p3-row-breakeven")).toHaveTextContent(/Hoà vốn\s*cần ≥ 3 đơn/);
    expect(within(block).queryByTestId("p3-verdict")).toBeNull();
    expect(screen.getByTestId("sd-floor")).toHaveTextContent("Trên giá sàn");
    expect(screen.getByTestId("sd-spend")).toHaveTextContent("trong trần 1,200,000 đ/ngày");
  });

  it("the detail carries the server forecast, one Số liệu đến dd/mm and the running Thực tế with đo chung", async () => {
    const forecast = {
      data_through: "2026-11-18",
      metrics: {
        profit: { hien_tai: 162572, du_kien: -2000, delta: -164572, delta_pct: -101.2, low: -90000, high: 50000, days: 14 },
        gmv: { hien_tai: 2000000, du_kien: 1900000, delta: -100000, delta_pct: -5, days: 14 },
      },
    };
    const measurement = {
      label: "Đã đo 5/14 ngày",
      measured_with: ["GIA-1"],
      actual: { days_measured: 5, days: 14, label: "Đã đo 5/14 ngày", final: false, metrics: { profit: { thuc_te: 40000, hien_tai: 58000, delta: -18000, delta_pct: -31, days_measured: 5, days: 14 } } },
    };
    renderReco(<CardPage from={null} id="card-voucher" />, fakeReco({ detail: detailOf(voucherCard(), { forecast, data_through: "2026-11-18", measurement }) }));
    const block = await screen.findByTestId("sd-result-card");
    expect(within(block).getByTestId("sd-through")).toHaveTextContent("Số liệu đến 18/11");
    expect(screen.getAllByText(/Số liệu đến/)).toHaveLength(1);
    // the server's forecast wins; a profit below 0 is the only red / Lỗ
    expect(within(block).getByTestId("p3-fc-profit-value")).toHaveTextContent("Lỗ 2,000 đ");
    expect(within(block).getByTestId("p3-fc-profit-value")).toHaveClass("sa-tone--down");
    expect(within(block).getByTestId("p3-fc-profit-sub")).toHaveTextContent("hiện tại: 162,572 đ · −164,572 đ (−101.2 %)");
    expect(block.textContent).not.toContain("90.000");
    expect(within(block).getByTestId("ac-profit")).toHaveTextContent("Thực tế: 40,000 đ · hiện tại: 58,000 đ · −18,000 đ (−31.0 %)");
    expect(within(block).getByTestId("ac-label")).toHaveTextContent("Đã đo 5/14 ngày");
    expect(within(block).getByTestId("ac-with")).toHaveTextContent("đo chung với GIA-1");
  });

  it("a card without an estimable result says — and keeps its Chi phí", async () => {
    const card = voucherCard({ result: { estimable: false, not_estimable: true, reason: "no_spec", message: "Chưa ước tính được", cost_total: 63000, option: null } });
    renderReco(<CardPage from={null} id="card-voucher" />, fakeReco({ detail: detailOf(card) }));
    const block = await screen.findByTestId("sd-not-estimable");
    expect(block).toHaveTextContent("—");
    expect(block).not.toHaveTextContent("ước tính");
    expect(block).toHaveTextContent("63,000 đ");
  });

  it("every change recomputes through the what-if endpoint (A -> B)", async () => {
    const reco = fakeReco({ whatif: voucherCardB() });
    renderReco(<CardPage from={null} id="card-voucher" />, reco);
    await screen.findByTestId("sd-whatif");
    expect(slider("Giá trị đơn hàng tối thiểu").value).toBe("299000");
    fireEvent.change(slider("Giá trị đơn hàng tối thiểu"), { target: { value: "200000" } });
    await waitFor(() => expect(screen.getByTestId("p3-row-margin")).toHaveTextContent("23.4 %"));
    expect(reco.calls.filter((c) => c.name === "whatif")).toHaveLength(1);
    expect(reco.calls.find((c) => c.name === "whatif")!.args).toEqual(["card-voucher", { min_spend: 200000 }, 1]);
    expect(screen.getByTestId("p3-row-breakeven")).toHaveTextContent(/Hoà vốn\s*cần ≥ 7 đơn/);
    expect(screen.getByText("Đã chỉnh")).toBeInTheDocument();
  });

  it("a ROAS target slider shows the campaign's current ROAS and starts at the version's own value", async () => {
    const base = adsCard();
    const roas = voucherCard({
      ...base,
      change_kind: "ads_roas_target",
      title: "Đổi Mục tiêu ROAS",
      inputs: { roas_target: 5 },
      whatif: { sliders: [{ key: "roas_target", label: "Mục tiêu ROAS", unit: "roas", min: 1, max: 50, step: 0.1, default: 5, current: 3.1 }] },
    });
    renderReco(<CardPage from={null} id="card-ads" />, fakeReco({ detail: detailOf(roas) }));
    expect(await screen.findByTestId("sd-current-roas_target")).toHaveTextContent("Hiện tại");
    expect(screen.getByTestId("sd-current-roas_target")).toHaveTextContent("Hiện tại 3.1");
    expect((screen.getByLabelText("Mục tiêu ROAS") as HTMLInputElement).value).toBe("5");
  });

  it("voucher inputs: value type, cap for %, the per-user limit that cannot be checked", async () => {
    const reco = fakeReco();
    renderReco(<CardPage from={null} id="card-voucher" />, reco);
    await screen.findByTestId("sd-voucher-type");
    expect(screen.getByTestId("sd-field-per-user")).toHaveTextContent("Không kiểm được từ dữ liệu");
    fireEvent.click(screen.getByRole("button", { name: "Tăng lượt sử dụng tối đa/người mua" }));
    await waitFor(() => expect(reco.calls.some((c) => c.name === "whatif")).toBe(true));
    expect(reco.calls.find((c) => c.name === "whatif")!.args[1]).toEqual({ per_user_limit: 3 });
    fireEvent.click(screen.getByRole("button", { name: "%" }));
    await screen.findByTestId("sd-field-pct");
    expect(slider("Mức giảm tối đa")).toBeInTheDocument();
    await waitFor(() => expect(reco.calls.filter((c) => c.name === "whatif").length).toBeGreaterThan(1));
    expect(reco.calls.filter((c) => c.name === "whatif").at(-1)!.args[1]).toMatchObject({ pct: 10, value: null, max_value: 15000 });
  });

  it("other families get their own inputs from the card", async () => {
    renderReco(<CardPage from={null} id="card-ads" />, fakeReco({ detail: detailOf(adsCard()) }));
    expect(await screen.findByRole("slider", { name: "Ngân sách / ngày" })).toBeInTheDocument();
    renderReco(<CardPage from={null} id="card-promo" />, fakeReco({ detail: detailOf(promotionCard()) }));
    expect(await screen.findByRole("slider", { name: "Mức giảm" })).toBeInTheDocument();
    renderReco(<CardPage from={null} id="card-pause" />, fakeReco({ detail: detailOf(pauseCard()) }));
    expect(await screen.findByText(/không có thông số để chỉnh/)).toBeInTheDocument();
  });

  it("'Xem phân tích ›' and 'Mở sản phẩm ›' link to the ranking row and the product", async () => {
    renderReco(<CardPage from={null} id="card-voucher" />, fakeReco());
    const why = await screen.findByTestId("sd-why");
    expect(within(why).getByRole("link", { name: "Xem phân tích ›" })).toHaveAttribute("href", "/phan-tich?kpi=aov&src=voucher&focus=BEP-S5&from=card&card=card-voucher");
    expect(within(why).getByRole("link", { name: "Mở sản phẩm ›" })).toHaveAttribute("href", "/san-pham/BEP-S5?from=card&card=card-voucher");
    expect(why).toHaveTextContent("Giỏ hàng trung bình 241.000đ");
  });
});

describe("giá sàn: cảnh báo, không khoá", () => {
  it("below the operating floor the approve button stays active; it opens the warning with each shortfall", async () => {
    const reco = fakeReco({ detail: detailOf(breachedVoucherCard()) });
    renderReco(<CardPage from={null} id="card-voucher" />, reco);
    const button = await screen.findByRole("button", { name: "Duyệt V1" });
    expect(button).toBeEnabled();
    expect(screen.getByTestId("sd-floor")).toHaveTextContent("khách trả 175,000 đ thấp hơn giá sàn vận hành 181,979 đ (thiếu 6,979 đ)");
    expect(screen.getByTestId("sd-approve-hint")).toHaveTextContent("V1 chạm giá sàn");
    fireEvent.click(button);
    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByRole("heading")).toHaveTextContent("Duyệt V1 dù chạm giá sàn?");
    expect(within(dialog).getAllByTestId("sv-warn-line")[0]).toHaveTextContent("Giá sàn: BEP-S5-CB, khách trả 175,000 đ thấp hơn sàn vận hành 181,979 đ, thiếu 6,979 đ (chưa lỗ).");
    expect(dialog).toHaveTextContent("Bạn vẫn có thể tiếp tục. Juli ghi lại rằng bạn đã xác nhận, kèm giờ, trên thẻ này.");
    expect(reco.calls.some((c) => c.name === "approve")).toBe(false);
  });

  it("'Quay lại' closes the warning and approves nothing; 'Vẫn tiếp tục' approves with acknowledge_breaches and shows the chip", async () => {
    const reco = fakeReco({ detail: detailOf(breachedVoucherCard()) });
    renderReco(<CardPage from={null} id="card-voucher" />, reco);
    fireEvent.click(await screen.findByRole("button", { name: "Duyệt V1" }));
    fireEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Quay lại" }));
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(reco.calls.some((c) => c.name === "approve")).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Duyệt V1" }));
    fireEvent.click(within(await screen.findByRole("alertdialog")).getByRole("button", { name: "Vẫn tiếp tục" }));
    await waitFor(() => expect(reco.calls.some((c) => c.name === "approve")).toBe(true));
    expect(reco.calls.find((c) => c.name === "approve")!.args[1]).toEqual({ inputs: null, chosenVersion: 1, acknowledgeBreaches: true });
    const outcome = await screen.findByTestId("sd-outcome");
    expect(outcome).toHaveTextContent("Đã duyệt");
    expect(screen.getByTestId("sd-ack")).toHaveTextContent(/^\s*Đã xác nhận vượt giá sàn · \d{2}\/\d{2}\/\d{4} \d{2}:\d{2}$/);
  });

  it("the server's 422 'reco_breach_unacknowledged' opens the same warning", async () => {
    const err = new ShopeeApiError(422, "reco_breach_unacknowledged", "acknowledge", { code: "reco_breach_unacknowledged", breaches: [{ type: "spend_cap", spend_after: 1_220_000, cap: 1_200_000 }] });
    const reco = fakeReco({}, { approve: err });
    renderReco(<CardPage from={null} id="card-voucher" />, reco);
    fireEvent.click(await screen.findByRole("button", { name: "Duyệt V1" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByRole("heading")).toHaveTextContent("Duyệt V1 dù vượt trần chi?");
    expect(dialog).toHaveTextContent("Trần chi: chi marketing 1,220,000 đ / ngày vượt trần 1,200,000 đ, vượt 20,000 đ mỗi ngày.");
  });

  it("the one tap still sets the maximum", async () => {
    const reco = fakeReco({ detail: detailOf(breachedVoucherCard()), whatif: (inputs) => (inputs["value"] === 18000 ? voucherCard({ inputs: { ...voucherCard().inputs, value: 18000 } }) : breachedVoucherCard()) });
    renderReco(<CardPage from={null} id="card-voucher" />, reco);
    const lock = await screen.findByTestId("sd-lock");
    fireEvent.click(within(lock).getByRole("button", { name: "Đặt về mức tối đa (18,000 đ)" }));
    await waitFor(() => expect(screen.queryByTestId("sd-lock")).toBeNull());
    expect(reco.calls.find((c) => c.name === "whatif")!.args.slice(1)).toEqual([{ value: 18000 }, 1]);
    expect(screen.getByTestId("sd-floor")).toHaveTextContent("Trên giá sàn");
  });

  it("names the absolute floor when the SKU is losing money", async () => {
    renderReco(<CardPage from={null} id="card-voucher" />, fakeReco({ detail: detailOf(breachedVoucherCard([OPERATING_BREACH, { ...ABSOLUTE_BREACH, sku: "BEP-S5-LX" }])) }));
    const floor = await screen.findByTestId("sd-floor");
    expect(floor).toHaveTextContent("181,979 đ");
    expect(floor).toHaveTextContent("giá sàn tuyệt đối 121,176 đ");
    expect(floor).toHaveTextContent("đang lỗ");
  });

  it("over the spend cap is said, in red", async () => {
    const card = voucherCard({ spend: { shop_chi_per_day_now: 1_190_000, card_dchi_per_day: 30000, shop_chi_per_day_after: 1_220_000, cap: 1_200_000, over_cap: true } });
    renderReco(<CardPage from={null} id="card-voucher" />, fakeReco({ detail: detailOf(card) }));
    expect(await screen.findByTestId("sd-spend")).toHaveTextContent("vượt trần 1,200,000 đ/ngày");
    expect(screen.getByRole("button", { name: "Duyệt V1" })).toBeEnabled();
  });
});

describe("quyết định của seller", () => {
  it("approves the proposal as it is, then the card moves to Đang thực hiện", async () => {
    const reco = fakeReco();
    renderReco(<CardPage from={null} id="card-voucher" />, reco);
    fireEvent.click(await screen.findByRole("button", { name: "Duyệt V1" }));
    await waitFor(() => expect(reco.calls.some((c) => c.name === "approve")).toBe(true));
    expect(reco.calls.find((c) => c.name === "approve")!.args).toEqual(["card-voucher", { inputs: null, chosenVersion: 1, acknowledgeBreaches: false }]);
    expect(await screen.findByTestId("sd-outcome")).toHaveTextContent("Đã duyệt");
  });

  it("approves with the values the seller moved", async () => {
    const reco = fakeReco({ whatif: voucherCardB() });
    renderReco(<CardPage from={null} id="card-voucher" />, reco);
    await screen.findByTestId("sd-whatif");
    fireEvent.change(slider("Giá trị đơn hàng tối thiểu"), { target: { value: "200000" } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Duyệt V1" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Duyệt V1" }));
    await waitFor(() => expect(reco.calls.some((c) => c.name === "approve")).toBe(true));
    expect(reco.calls.find((c) => c.name === "approve")!.args[1]).toEqual({ inputs: { min_spend: 200000 }, chosenVersion: 1, acknowledgeBreaches: false });
  });

  it("the approve button waits while the numbers are being recomputed", async () => {
    renderReco(<CardPage from={null} id="card-voucher" />, fakeReco());
    await screen.findByTestId("sd-whatif");
    fireEvent.change(slider("Số ngày"), { target: { value: "20" } });
    expect(screen.getByRole("button", { name: /^Duyệt V1$/ })).toBeDisabled();
    expect(screen.getByText("Đang tính lại…")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: /^Duyệt V1$/ })).toBeEnabled());
  });

  it("requests a change with the note and the slider values being viewed", async () => {
    const reco = fakeReco({ whatif: voucherCardB() });
    renderReco(<CardPage from={null} id="card-voucher" />, reco);
    await screen.findByTestId("sd-whatif");
    fireEvent.change(slider("Giá trị đơn hàng tối thiểu"), { target: { value: "200000" } });
    await waitFor(() => expect(screen.getByRole("button", { name: "Yêu cầu chỉnh" })).toBeEnabled());
    fireEvent.click(screen.getByRole("button", { name: "Yêu cầu chỉnh" }));
    const dialog = await screen.findByTestId("sd-request-dialog");
    expect(within(dialog).getByRole("button", { name: "Gửi yêu cầu" })).toBeDisabled();
    expect(screen.getByTestId("sd-request-viewing")).toHaveTextContent("giá trị đơn hàng tối thiểu 200,000 đ");
    fireEvent.change(within(dialog).getByRole("textbox"), { target: { value: "Giảm số lượng còn 30" } });
    fireEvent.click(within(dialog).getByRole("button", { name: "Gửi yêu cầu" }));
    await waitFor(() => expect(reco.calls.some((c) => c.name === "requestChange")).toBe(true));
    const [, note] = reco.calls.find((c) => c.name === "requestChange")!.args as [string, string];
    expect(note).toContain("Giảm số lượng còn 30");
    expect(note).toContain("Giá trị đang xem:");
    expect(note).toContain("giá trị đơn hàng tối thiểu 200,000 đ");
    expect(await screen.findByTestId("sd-outcome")).toHaveTextContent("Đã gửi yêu cầu chỉnh");
  });

  it("dismisses with an ADR-107 reason, or with none", async () => {
    const reco = fakeReco();
    renderReco(<CardPage from={null} id="card-voucher" />, reco);
    fireEvent.click(await screen.findByRole("button", { name: "Bỏ qua" }));
    const dialog = await screen.findByTestId("sd-dismiss-dialog");
    const labels = within(dialog).getAllByRole("radio").map((r) => r.closest("label")!.textContent);
    expect(labels).toEqual(["Sản phẩm này không cần thay đổi", "Phân tích/gợi ý sai", "Không hiểu gợi ý (cần tìm hiểu thêm)", "Tôi đã làm việc này rồi", "Để sau"]);
    fireEvent.click(within(dialog).getByRole("radio", { name: "Tôi đã làm việc này rồi" }));
    fireEvent.click(within(dialog).getByRole("button", { name: "Bỏ qua thẻ" }));
    await waitFor(() => expect(reco.calls.some((c) => c.name === "dismiss")).toBe(true));
    expect(reco.calls.find((c) => c.name === "dismiss")!.args).toEqual(["card-voucher", { reasonCode: "already_done", note: null }]);
  });

  it("a dismiss without a reason is allowed (recorded as unspecified server-side)", async () => {
    const reco = fakeReco();
    renderReco(<CardPage from={null} id="card-voucher" />, reco);
    fireEvent.click(await screen.findByRole("button", { name: "Bỏ qua" }));
    fireEvent.click(within(await screen.findByTestId("sd-dismiss-dialog")).getByRole("button", { name: "Bỏ qua thẻ" }));
    await waitFor(() => expect(reco.calls.find((c) => c.name === "dismiss")?.args).toEqual(["card-voucher", { reasonCode: null, note: null }]));
  });

  it("a refused approval shows the server's sentence and keeps the card", async () => {
    const reco = fakeReco({}, { approve: new ShopeeApiError(422, "reco_floor_breach", "inputs put a SKU under its floor price") });
    renderReco(<CardPage from={null} id="card-voucher" />, reco);
    fireEvent.click(await screen.findByRole("button", { name: /^Duyệt V1$/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent("inputs put a SKU under its floor price");
    expect(screen.queryByTestId("sd-outcome")).toBeNull();
  });

  it("Xem như shop (read-only): what-if works, no decision buttons", async () => {
    const reco = fakeReco({ whatif: voucherCardB() });
    renderReco(<CardPage from={null} id="card-voucher" />, reco, { readOnly: true });
    await screen.findByTestId("sd-whatif");
    expect(screen.queryByRole("button", { name: /^Duyệt V1$/ })).toBeNull();
    fireEvent.change(slider("Giá trị đơn hàng tối thiểu"), { target: { value: "200000" } });
    await waitFor(() => expect(screen.getByTestId("p3-row-margin")).toHaveTextContent("23.4 %"));
  });

  it("a draft in the Ops tab can be sent to the shop, or taken back", async () => {
    const reco = fakeReco({ detail: detailOf(voucherCard(), { status: "draft" }) });
    renderReco(<CardPage from={null} id="card-voucher" />, reco, { staff: true });
    fireEvent.click(await screen.findByRole("button", { name: "Gửi cho shop" }));
    await waitFor(() => expect(reco.calls.find((c) => c.name === "publish")?.args).toEqual([["card-voucher"]]));
    expect(screen.queryByRole("button", { name: /^Duyệt V1$/ })).toBeNull();
    await act(async () => undefined);
  });

  it("Gỡ thẻ on an open card in the Ops tab: in-page confirmation with a reason, then withdrawn", async () => {
    const reco = fakeReco({ detail: detailOf(voucherCard(), { status: "approved" }) });
    renderReco(<CardPage from={null} id="card-voucher" />, reco, { staff: true });
    fireEvent.click(await screen.findByTestId("sd-withdraw"));
    const dialog = await screen.findByTestId("sd-withdraw-dialog");
    expect(reco.calls.some((c) => c.name === "withdraw")).toBe(false);
    expect(within(dialog).getAllByRole("option").map((o) => o.textContent)).toEqual(["Không phù hợp", "Trùng thẻ khác", "Đã làm ngoài Juli", "Khác"]);
    fireEvent.change(within(dialog).getByTestId("sd-withdraw-reason"), { target: { value: "done_outside" } });
    fireEvent.click(within(dialog).getByTestId("sd-withdraw-confirm"));
    await waitFor(() => expect(reco.calls.find((c) => c.name === "withdraw")?.args).toEqual(["card-voucher", { reasonCode: "done_outside", note: null }]));
    expect(await screen.findByTestId("sd-outcome")).toHaveTextContent("Đã gỡ thẻ");
  });

  it("a card sent back for a change can still be dismissed by the seller", async () => {
    const reco = fakeReco({ detail: detailOf(voucherCard(), { status: "changes_requested" }) });
    renderReco(<CardPage from={null} id="card-voucher" />, reco);
    expect(await screen.findByRole("button", { name: "Bỏ qua" })).toBeEnabled();
  });
});

describe("thẻ nhiều đối tượng, combo cũ và nhóm (P97)", () => {
  it("shows the targets of a many-target card with the fill mode, a floor breach flagged on its target", async () => {
    const detail = detailOf(voucherCard(), {
      targets: [
        { id: "GT-A", kind: "item", name: "Găng tay cao su A", ok: true, dgmv_p50: -25_000, dprofit_p50: 12_000, cost_month: 25_000, floor_ok: true },
        { id: "TR-B", kind: "item", name: "Túi rác sinh học B", ok: true, dgmv_p50: -6_000, dprofit_p50: null, cost_month: 6_000, floor_ok: false },
        { id: "KX-C", kind: "item", name: "Khăn giấy C", ok: false, refusal: { code: "no_order_lines", message: "Sản phẩm chưa có đơn trong kỳ." } },
      ],
      fill: { mode: "per_target", targets: 3 },
    });
    renderReco(<CardPage from={null} id="card-voucher" />, fakeReco({ detail }));
    const box = await screen.findByTestId("sd-targets");
    expect(box).toHaveTextContent("Áp dụng cho 3 sản phẩm");
    expect(within(screen.getByTestId("sd-target-TR-B")).getByText("Chạm giá sàn")).toBeInTheDocument();
    expect(screen.getByTestId("sd-target-TR-B")).toHaveTextContent("chưa tính");
    expect(screen.getByTestId("sd-target-KX-C")).toHaveTextContent("Sản phẩm chưa có đơn trong kỳ.");
  });

  it("marks a combo saved as a fixed basket as legacy, and shows the groups a card was approved in", async () => {
    const detail = detailOf(voucherCard(), {
      legacy: { code: "combo_basket", label: "Combo kiểu cũ (giỏ cố định)", note: "Vẫn đọc được." },
      groups: [{ name: "A", letter: "A", code: "JC-2611-0007-GA", versions: [1, 2], start: "2026-11-10", end: "2026-11-16", days: 7 }],
    });
    renderReco(<CardPage from={null} id="card-voucher" />, fakeReco({ detail }));
    expect(await screen.findByTestId("sd-legacy")).toHaveTextContent("Combo kiểu cũ (giỏ cố định)");
    expect(screen.getByTestId("sd-group-A")).toHaveTextContent("Nhóm A · JC-2611-0007-GA · 10/11 – 16/11");
  });
});
