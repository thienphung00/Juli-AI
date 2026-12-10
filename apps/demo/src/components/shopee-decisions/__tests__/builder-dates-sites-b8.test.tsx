import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { pickerProducts } from "../../../lib/shopee-decisions/__tests__/builder-fixtures";
import type { AdsRequest, BuilderP98Api } from "../../../lib/shopee-decisions/builder-p98-api";
import { DateField } from "../../date-field";
import { AdsBuilder } from "../ads-builder";

/** B8 (M17), every remaining date input: dd/mm/yyyy typed under an en-US browser, and a cleared optional day stays clearable. */

beforeEach(() => {
  vi.spyOn(window.navigator, "language", "get").mockReturnValue("en-US");
});
afterEach(() => vi.restoreAllMocks());

describe("ads builder dates", () => {
  it("09/12/2026 to 12/12/2026 reach the API as 2026-12-09 and 2026-12-12", () => {
    const calls: AdsRequest[] = [];
    const api = { ads: (r: AdsRequest) => (calls.push(r), Promise.reject(new Error("stop"))) } as unknown as BuilderP98Api;
    const products = pickerProducts().products;
    render(<AdsBuilder api={api} products={products} />);
    fireEvent.click(screen.getByRole("button", { name: products[0]!.name }));
    fireEvent.change(screen.getByLabelText("Ngân sách hàng ngày 1 (đ)"), { target: { value: "150000" } });
    fireEvent.change(screen.getByLabelText("Ngày bắt đầu 1"), { target: { value: "09/12/2026" } });
    fireEvent.change(screen.getByLabelText("Ngày kết thúc 1 (không bắt buộc)"), { target: { value: "12/12/2026" } });
    expect(screen.getByLabelText("Ngày bắt đầu 1")).toHaveValue("09/12/2026");
    fireEvent.click(screen.getByTestId("ads-calc"));
    expect(calls[0]!.setups[0]).toMatchObject({ start_date: "2026-12-09", end_date: "2026-12-12" });
  });
});

describe("DateField", () => {
  it("clearing the text gives an empty day (optional dates can be removed)", () => {
    const seen: string[] = [];
    render(<DateField ariaLabel="Ngày" onChange={(v) => seen.push(v)} value="2026-12-09" />);
    fireEvent.change(screen.getByLabelText("Ngày"), { target: { value: "" } });
    expect(seen).toEqual([""]);
  });

  it("a half-typed day waits; testId and input attributes pass through", () => {
    const seen: string[] = [];
    render(<DateField ariaLabel="Ngày" inputProps={{ disabled: true, title: "Chỉ xem" }} onChange={(v) => seen.push(v)} testId="d1" value="" />);
    const input = screen.getByTestId("d1");
    expect(input).toBeDisabled();
    expect(input).toHaveAttribute("title", "Chỉ xem");
    fireEvent.change(input, { target: { value: "09/12" } });
    expect(seen).toEqual([]);
  });
});
