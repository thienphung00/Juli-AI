import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { buildVersion, initialForms, type Forms } from "../../../lib/shopee-decisions/builder-p92";
import { pickerProducts, variationList } from "../../../lib/shopee-decisions/__tests__/builder-fixtures";
import { ComboPanel, DealSocPanel, VoucherPanel } from "../builder-p92/panels-offers";
import { TextIn, type PanelCtx } from "../builder-p92/shared";

/**
 * B8 (M17): the builder's date inputs read and write dd/mm/yyyy in every browser locale. An en-US
 * `<input type="date">` turned 09/12 into 12 Sep, so a 4-day voucher (09/12 to 12/12) became a 3-month run
 * ("Chạy tối đa 90 ngày"). Typed text goes through DateField; the form keeps ISO.
 */

const ctx = { product: pickerProducts().products[0]!, variations: variationList().variations.slice(0, 2) };
const panelCtx = { api: { coPurchase: () => Promise.reject(new Error("none")) }, product: ctx.product, variations: ctx.variations, products: [], outcome: null, shopAov: null, productAov: null, narrow: false, costLink: "", market: null } as unknown as PanelCtx;

beforeEach(() => {
  vi.spyOn(window.navigator, "language", "get").mockReturnValue("en-US");
  vi.spyOn(window.navigator, "languages", "get").mockReturnValue(["en-US"]);
});
afterEach(() => vi.restoreAllMocks());

function typeDay(label: string, text: string): void {
  fireEvent.change(screen.getByLabelText(label), { target: { value: text } });
}

function Harness<K extends "voucher" | "combo" | "deal_soc">({ kind, onForm }: { readonly kind: K; readonly onForm: (f: Forms) => void }) {
  const [forms, setForms] = useState<Forms>(() => initialForms());
  const set = (patch: Partial<Forms[K]>) => {
    const next = { ...forms, [kind]: { ...forms[kind], ...patch } } as Forms;
    setForms(next);
    onForm(next);
  };
  if (kind === "voucher") return <VoucherPanel ctx={panelCtx} form={forms.voucher} set={set as never} />;
  if (kind === "combo") return <ComboPanel ctx={panelCtx} form={forms.combo} set={set as never} />;
  return <DealSocPanel ctx={panelCtx} form={forms.deal_soc} set={set as never} />;
}

describe.each([["voucher"], ["combo"], ["deal_soc"]] as const)("%s dates under an en-US browser", (kind) => {
  it("typing 09/12/2026 to 12/12/2026 is stored as ISO days and shows as dd/mm/yyyy", () => {
    let last: Forms | null = null;
    render(<Harness kind={kind} onForm={(f) => (last = f)} />);
    typeDay("Bắt đầu", "09/12/2026");
    typeDay("Kết thúc", "12/12/2026");
    expect(last).not.toBeNull();
    const form = (last as unknown as Forms)[kind] as { start: string; end: string };
    expect([form.start, form.end]).toEqual(["2026-12-09", "2026-12-12"]);
    expect(screen.getByLabelText("Bắt đầu")).toHaveValue("09/12/2026");
    expect(screen.getByLabelText("Bắt đầu")).toHaveAttribute("type", "text");
  });
});

describe("the date field of the shared TextIn", () => {
  it("type=date renders DateField (dd/mm/yyyy placeholder); type=datetime-local renders DateTimeField", () => {
    render(
      <>
        <TextIn label="Ngày" onChange={() => undefined} type="date" value="2026-12-09" />
        <TextIn label="Giờ" onChange={() => undefined} type="datetime-local" value="2026-12-09T10:00" />
      </>,
    );
    expect(screen.getByLabelText("Ngày")).toHaveValue("09/12/2026");
    expect(screen.getByLabelText("Ngày")).toHaveAttribute("placeholder", "dd/mm/yyyy");
    expect(screen.getByLabelText("Giờ")).toHaveValue("09/12/2026 10:00");
    expect(screen.getByLabelText("Giờ")).toHaveAttribute("type", "text");
  });
});

describe("voucher span", () => {
  const f = initialForms();
  const voucher = (start: string, end: string) => buildVersion("voucher", { ...f, voucher: { ...f.voucher, value: "5000", min: "100000", start, end } }, ctx);

  it("09/12 to 12/12 is a 4-day voucher: no span problem", () => {
    const built = voucher("2026-12-09", "2026-12-12");
    expect(built.problem).toBeNull();
    expect(built.version).toMatchObject({ start: "2026-12-09", end: "2026-12-12" });
  });

  it("the 90-day limit is counted in days, both ends included: 90 days passes, 91 states 91 ngày", () => {
    expect(voucher("2026-12-09", "2027-03-08").problem).toBeNull();
    const text = voucher("2026-12-09", "2027-03-09").problem ?? "";
    expect(text).toBe("Từ 09/12/2026 đến 09/03/2027 là 91 ngày, chạy tối đa 90 ngày.");
  });

  it("a span over 90 days names both dates and the number of days", () => {
    const text = voucher("2026-12-09", "2027-04-01").problem ?? "";
    expect(text).toContain("09/12/2026");
    expect(text).toContain("01/04/2027");
    expect(text).toBe("Từ 09/12/2026 đến 01/04/2027 là 114 ngày, chạy tối đa 90 ngày.");
    expect(text).toMatch(/114 ngày/);
    expect(text).toMatch(/90 ngày/);
  });

  it("an end before the start names both dates", () => {
    const text = voucher("2026-12-12", "2026-12-09").problem ?? "";
    expect(text).toContain("12/12/2026");
    expect(text).toContain("09/12/2026");
  });
});
