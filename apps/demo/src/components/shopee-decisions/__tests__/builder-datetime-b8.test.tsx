import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { pickerProducts, variationList } from "../../../lib/shopee-decisions/__tests__/builder-fixtures";
import { buildVersion, initialForms, type Forms } from "../../../lib/shopee-decisions/builder-p92";
import { DateTimeField, parseDayTime } from "../../date-field";
import { AdsPanel } from "../builder-p92/panels-listing";
import { PriceFlashPanel } from "../builder-p92/panels-offers";
import type { PanelCtx } from "../builder-p92/shared";

/** B8: date-time and listing-panel dates read and write dd/mm/yyyy in an en-US browser. */

const product = pickerProducts().products[0]!;
const variations = variationList().variations.slice(0, 2);
const adsApi = { adsCampaigns: vi.fn().mockResolvedValue({ daily_cap: null, campaigns: [] }), coPurchase: () => Promise.reject(new Error("none")) };
const panelCtx = { api: adsApi, product, variations, products: [product], outcome: null, shopAov: null, productAov: null, narrow: false, costLink: "", market: null } as unknown as PanelCtx;

beforeEach(() => {
  vi.spyOn(window.navigator, "language", "get").mockReturnValue("en-US");
  vi.spyOn(window.navigator, "languages", "get").mockReturnValue(["en-US"]);
});
afterEach(() => vi.restoreAllMocks());

describe("parseDayTime", () => {
  it("reads dd/mm/yyyy HH:mm and ISO, rejects impossible days and times", () => {
    expect(parseDayTime("09/12/2026 14:30")).toBe("2026-12-09T14:30");
    expect(parseDayTime("2026-12-09T09:05")).toBe("2026-12-09T09:05");
    expect(parseDayTime("31/02/2026 10:00")).toBeNull();
    expect(parseDayTime("09/12/2026 24:00")).toBeNull();
    expect(parseDayTime("09/12/2026 10:60")).toBeNull();
    expect(parseDayTime("09/12/2026")).toBeNull();
  });
});

describe("DateTimeField", () => {
  function Host({ onValue }: { readonly onValue: (v: string) => void }) {
    const [v, setV] = useState("");
    return <DateTimeField ariaLabel="Lúc" onChange={(x) => { setV(x); onValue(x); }} value={v} />;
  }
  it("shows dd/mm/yyyy HH:mm, gives local ISO, clears on empty, keeps an invalid draft without changing the value", () => {
    const seen: string[] = [];
    render(<Host onValue={(x) => seen.push(x)} />);
    const input = screen.getByLabelText("Lúc");
    expect(input).toHaveAttribute("type", "text");
    expect(input).toHaveAttribute("placeholder", "dd/mm/yyyy HH:mm");
    fireEvent.change(input, { target: { value: "09/12/2026 14:30" } });
    expect(seen).toEqual(["2026-12-09T14:30"]);
    expect(input).toHaveValue("09/12/2026 14:30");
    fireEvent.change(input, { target: { value: "09/12/2026 25:00" } });
    expect(seen).toEqual(["2026-12-09T14:30"]);
    expect(input).toHaveValue("09/12/2026 25:00");
    fireEvent.change(input, { target: { value: "" } });
    expect(seen.at(-1)).toBe("");
  });
});

describe("flash-sale slot start under en-US", () => {
  it("typing 09/12/2026 14:30 sends slot_start 2026-12-09T14:30", () => {
    let last: Forms | null = null;
    function Harness() {
      const [forms, setForms] = useState<Forms>(() => {
        const f = initialForms();
        return { ...f, price_flash: { ...f.price_flash, what: "flash_sale", units: "5", rows: [{ variationId: variations[0]!.variation_id, value: "20" } as never] } };
      });
      const set = (patch: Partial<Forms["price_flash"]>) => {
        const next = { ...forms, price_flash: { ...forms.price_flash, ...patch } };
        setForms(next);
        last = next;
      };
      return <PriceFlashPanel ctx={panelCtx} form={forms.price_flash} set={set as never} />;
    }
    render(<Harness />);
    fireEvent.change(screen.getByLabelText("Lựa chọn khung giờ"), { target: { value: "09/12/2026 14:30" } });
    expect((last as unknown as Forms).price_flash.slotStart).toBe("2026-12-09T14:30");
    expect(screen.getByLabelText("Lựa chọn khung giờ")).toHaveValue("09/12/2026 14:30");
    const f = initialForms();
    const built = buildVersion("price_flash", { ...f, price_flash: { ...f.price_flash, slotStart: "2026-12-09T14:30" } }, { product, variations });
    if (built.version) expect(built.version).toMatchObject({ slot_start: "2026-12-09T14:30" });
  });
});

describe("listing panel (Dịch vụ hiển thị) dates under en-US", () => {
  it("Bắt đầu / Kết thúc are dd/mm/yyyy text fields storing ISO days", async () => {
    let last: Forms | null = null;
    function Harness() {
      const [forms, setForms] = useState<Forms>(() => initialForms());
      const set = (patch: Partial<Forms["ads"]>) => {
        const next = { ...forms, ads: { ...forms.ads, ...patch } };
        setForms(next);
        last = next;
      };
      return <AdsPanel ctx={panelCtx} form={forms.ads} set={set as never} />;
    }
    render(<Harness />);
    await waitFor(() => expect(adsApi.adsCampaigns).toHaveBeenCalled());
    const start = screen.getByLabelText("Bắt đầu");
    const end = screen.getByLabelText("Kết thúc");
    expect(start).toHaveAttribute("type", "text");
    fireEvent.change(start, { target: { value: "09/12/2026" } });
    fireEvent.change(end, { target: { value: "12/12/2026" } });
    const ads = (last as unknown as Forms).ads;
    expect([ads.start, ads.end]).toEqual(["2026-12-09", "2026-12-12"]);
    expect(screen.getByLabelText("Bắt đầu")).toHaveValue("09/12/2026");
    expect(screen.getByLabelText("Kết thúc")).toHaveValue("12/12/2026");
  });
});

describe("Seller Centre names (B8)", () => {
  it("the voucher form and the listing panel use the Seller Centre words", async () => {
    const { VoucherPanel } = await import("../builder-p92/panels-offers");
    const f = initialForms();
    const { unmount } = render(<VoucherPanel ctx={panelCtx} form={{ ...f.voucher, dtype: "pct" }} set={() => undefined} />);
    for (const t of ["Voucher toàn Shop", "Voucher sản phẩm", "Theo số tiền", "Theo phần trăm"]) expect(screen.getByText(t)).toBeInTheDocument();
    for (const l of ["Mức giảm tối đa", "Giá trị đơn hàng tối thiểu", "Tổng lượt sử dụng tối đa", "Lượt sử dụng tối đa/Người mua"]) expect(screen.getByLabelText(l)).toBeInTheDocument();
    unmount();
    render(<AdsPanel ctx={panelCtx} form={{ ...f.ads, lever: "roas" }} set={() => undefined} />);
    await waitFor(() => expect(adsApi.adsCampaigns).toHaveBeenCalled());
    expect(screen.getByText("Tối Đa Doanh Thu ROAS Tối Ưu bởi Hệ Thống")).toBeInTheDocument();
    expect(screen.getByText("Tối đa Doanh thu Tùy chỉnh ROAS")).toBeInTheDocument();
  });

  it("one voucher field shows one name: the form label equals its version fact label and its validation text", async () => {
    const { VoucherPanel } = await import("../builder-p92/panels-offers");
    const { versionFacts } = await import("../../../lib/shopee-decisions/builder-p92");
    const { FIELD_LABELS } = await import("../../../lib/shopee-decisions/builder-api");
    const f = initialForms();
    render(<VoucherPanel ctx={panelCtx} form={{ ...f.voucher, dtype: "pct" }} set={() => undefined} />);
    const facts = versionFacts({ kind: "voucher", scope: "shop", discount_type: "pct", value: 10, min_spend: 1000, max_value: 5000, usage_limit: 5, per_buyer_limit: 1 }, { products: {}, variations: {} }).facts;
    const byKey = Object.fromEntries(facts.map((x) => [x.key, x.label]));
    const pairs: ReadonlyArray<readonly [string, string, string]> = [
      ["min", "min_spend", "Giá trị đơn hàng tối thiểu"],
      ["max", "max_value", "Mức giảm tối đa"],
      ["usage", "usage_limit", "Tổng lượt sử dụng tối đa"],
      ["per_buyer", "per_buyer_limit", "Lượt sử dụng tối đa/Người mua"],
    ];
    for (const [factKey, apiKey, name] of pairs) {
      expect(screen.getByLabelText(name)).toBeInTheDocument();
      expect(byKey[factKey]).toBe(name);
      expect(FIELD_LABELS[apiKey]).toBe(name);
    }
  });
  it("Q125: the stored add-on limit reads like the sheet, the per-add-on row keeps 'Giới hạn mỗi đơn'", async () => {
    const { FIELD_LABELS } = await import("../../../lib/shopee-decisions/builder-api");
    expect(FIELD_LABELS.limit_per_order).toBe("Giới hạn sản phẩm mua kèm");
  });
});
