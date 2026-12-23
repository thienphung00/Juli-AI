import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { EngineWindowSettings } from "../components/engine-window/engine-window-settings";
import { SettingsTabs, readSettingsTab } from "../components/quyet-dinh/settings-rules";
import { QdApiError } from "../lib/quyet-dinh/client-types";
import type { ShopRules } from "../lib/quyet-dinh/types";

const AUTH = { token: "t", shopId: "s1" };

function rules(days: number | null): ShopRules {
  return {
    engine_window: days === null ? undefined : { value: days, set_by: null, set_by_user_id: null, set_at: null },
  } as unknown as ShopRules;
}

function setup(days: number | null = 7, putRule = vi.fn().mockResolvedValue(undefined)) {
  const fetchRules = vi.fn().mockResolvedValue(rules(days));
  render(<EngineWindowSettings auth={AUTH} fetchRules={fetchRules} putRule={putRule} shopName="Shop A" />);
  return { fetchRules, putRule };
}

describe("Cài đặt › Cửa sổ phân tích", () => {
  it("offers 7, 30 and 90 ngày and marks the saved one", async () => {
    setup(30);
    const group = await screen.findByRole("radiogroup", { name: "Cửa sổ phân tích" });
    expect(group).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: "7 ngày" })).toHaveAttribute("aria-checked", "false");
    expect(screen.getByRole("radio", { name: "30 ngày" })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByRole("radio", { name: "90 ngày" })).toHaveAttribute("aria-checked", "false");
  });

  it("falls back to 7 when the payload has no value", async () => {
    setup(null);
    expect(await screen.findByRole("radio", { name: "7 ngày" })).toHaveAttribute("aria-checked", "true");
  });

  it("saves the pick through putRule as a seller rule", async () => {
    const { putRule, fetchRules } = setup(7);
    await userEvent.click(await screen.findByRole("radio", { name: "90 ngày" }));
    await waitFor(() => expect(putRule).toHaveBeenCalledTimes(1));
    expect(putRule).toHaveBeenCalledWith(expect.objectContaining({ shopId: "s1" }), "engine_window", 90, "seller", null);
    await waitFor(() => expect(fetchRules.mock.calls.length).toBeGreaterThanOrEqual(2));
  });

  it("shows the rules error line and keeps the old choice when the save fails", async () => {
    const putRule = vi.fn().mockRejectedValue(new QdApiError(422, null, "bad"));
    setup(7, putRule);
    await userEvent.click(await screen.findByRole("radio", { name: "30 ngày" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Chỉ chọn 7, 30 hoặc 90 ngày.");
    expect(screen.getByRole("radio", { name: "7 ngày" })).toHaveAttribute("aria-checked", "true");
  });

  it("shows no caption under the choice", async () => {
    setup(7);
    await screen.findByRole("radiogroup", { name: "Cửa sổ phân tích" });
    expect(screen.queryByText(/ước tính|mặc định|để/i)).not.toBeInTheDocument();
  });
});

describe("Settings tab wiring", () => {
  it("has the tab on both platforms (it is not a Shopee-only data tab)", () => {
    const { rerender } = render(<SettingsTabs active="rules" onChange={() => {}} showEngine showShopData={false} />);
    expect(screen.getByRole("tab", { name: "Cửa sổ phân tích" })).toBeInTheDocument();
    rerender(<SettingsTabs active="rules" onChange={() => {}} showEngine showShopData />);
    expect(screen.getByRole("tab", { name: "Cửa sổ phân tích" })).toBeInTheDocument();
  });

  it("is offered to a partner account too (R19: the sample copies the seller app)", () => {
    render(<SettingsTabs active="rules" onChange={() => {}} showEngine showShopData={false} />);
    expect(screen.getByRole("tab", { name: "Cửa sổ phân tích" })).toBeInTheDocument();
  });

  it("opens from ?tab=cua-so-phan-tich", () => {
    expect(readSettingsTab("?tab=cua-so-phan-tich")).toBe("engine");
  });
});
