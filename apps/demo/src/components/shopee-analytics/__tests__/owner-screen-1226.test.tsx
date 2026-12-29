import { render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { CHANNEL_KEYS } from "../../../lib/shopee-analytics/types";
import { channelName, channelRowLabel } from "../../../lib/platform-labels";
import { CHANNEL_ROW_LABELS } from "../../../lib/metrics/channel-labels.generated";
import { channelSplit, fakeApi } from "../../../lib/shopee-analytics/__tests__/fixtures";
import { ProfitSplitTable, overlapRow } from "../profit-split";
import { TongQuanView } from "../tong-quan";
import { params, renderWith } from "./harness";

vi.setConfig({ testTimeout: 30_000 });

describe("owner-screen-1226 (v10 §6.7)", () => {
  it("E17 / rule 6: every channel key has a label on both platforms, never the raw key", () => {
    for (const platform of ["shopee", "tiktok"] as const) {
      for (const key of CHANNEL_KEYS) {
        const label = channelName(platform, key);
        expect(label, `${platform}:${key}`).toBeTruthy();
        expect(label, `${platform}:${key}`).not.toBe(key);
      }
    }
  });

  it("rule 6: a key the backend labels has no second spelling here, it reads the generated backend label", () => {
    for (const platform of ["shopee", "tiktok"] as const) {
      const table = CHANNEL_ROW_LABELS[platform];
      expect(Object.keys(table)).toEqual(expect.arrayContaining(["organic", "ads", "ads_product", "ads_livestream", "ads_other", "channel_overlap"]));
      for (const [key, label] of Object.entries(table)) expect(channelName(platform, key), `${platform}:${key}`).toBe(label);
    }
  });

  it("rule 6: the backend's label wins over the table's", () => {
    expect(channelRowLabel("shopee", { key: "ads_other", label: "Khác" })).toBe("Khác");
    expect(channelRowLabel("shopee", { key: "ads_other" })).toBe("Khác");
  });

  it("E15 / rule 4: the Tổng chi phí tile lists parts that add up to it, Ưu đãi outside", async () => {
    const base = channelSplit();
    const kpis = { ...base.kpis, cost_cogs: 500, cost_packaging: 20, cost_fees: 300, cost_shipping: 0, cost_other: 0, cost_ads: 200, cost_affiliate: 22, cost_offers: 130, cost_marketing: 352, cost_total: 1042 };
    renderWith(<TongQuanView params={params()} />, fakeApi({ split: { ...base, kpis } }));
    const tile = await screen.findByTestId("sa-tile-cost-total");
    await waitFor(() => expect(within(tile).getByTestId("sa-cost-total-ads")).toBeTruthy());
    expect(within(tile).queryByTestId("sa-cost-marketing")).toBeNull();
    expect(within(tile).queryByTestId("sa-cost-offers")).toBeNull();
    const listed = ["cogs", "packaging", "fees", "shipping", "total-ads", "total-affiliate", "other"]
      .map((k) => within(tile).queryByTestId(`sa-cost-${k}`))
      .filter((el) => el !== null);
    expect(listed.length).toBe(7);
    expect(kpis.cost_cogs + kpis.cost_packaging + kpis.cost_fees + kpis.cost_shipping + kpis.cost_ads + kpis.cost_affiliate + kpis.cost_other).toBe(kpis.cost_total);
  });

  it("E14 / E20: the profit split shows the overlap line and names the unflagged orders", () => {
    const row = { gmv: 10, orders: 1, net_revenue: 9, cost_offers: 0, contribution: 5, cost_ads: 0, cost_affiliate: 0, profit: 5 };
    render(
      <ProfitSplitTable
        days={7}
        mode="total"
        split={{
          level: "shop",
          columns: ["gmv", "orders", "profit"],
          rows: { organic: row, ads: row, affiliate: { ...row, unflagged_orders: 1 } },
          unattributed: null,
          channel_overlap: { gmv: 10, orders: 0 },
          total: { ...row, gmv: 20, orders: 3, profit: 15 },
        }}
      />,
    );
    expect(screen.getByTestId("sa-split-affiliate-tag")).toHaveTextContent("1 đơn chưa gắn cờ");
    expect(screen.getByTestId("sa-split-channel_overlap")).toHaveTextContent("GMV trùng giữa các kênh");
    expect(screen.getByTestId("sa-split-channel_overlap-profit")).toHaveTextContent("—");
    expect(overlapRow({ gmv: 10, orders: 0 }, ["gmv", "orders", "profit"])).toEqual({ gmv: -10, orders: -0, profit: null });
  });
});
