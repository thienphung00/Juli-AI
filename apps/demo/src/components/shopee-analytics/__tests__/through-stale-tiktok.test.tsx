import { screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { channelSplit, fakeApi, metricView } from "../../../lib/shopee-analytics/__tests__/fixtures";
import { PhanTichPageView } from "../phan-tich-view";
import { TongQuanView } from "../tong-quan";
import { params, renderWith } from "./harness";

vi.setConfig({ testTimeout: 30_000 });

/** "Today" is 2026-11-20 noon VN time (05:00Z). */
const NOW = "2026-11-20T05:00:00Z";
afterEach(() => vi.useRealTimers());
const pinNow = () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date(NOW));
};
const through = (kpis: string) => channelSplit({ data_through: { kpis, channels: kpis, plan: kpis } });

describe("GAP freshness label · a TikTok shop's Số liệu đến line (D852)", () => {
  it("TikTok Tổng quan shows the shop's last data day, not today", async () => {
    pinNow();
    renderWith(<TongQuanView params={params()} />, fakeApi({ split: through("2026-11-18") }), { platform: "tiktok" });
    await waitFor(() => expect(screen.getByTestId("sa-through-kpis")).toHaveTextContent(/^Số liệu đến 18\/11$/));
  });

  it("is not amber at exactly 2 days old", async () => {
    pinNow();
    renderWith(<TongQuanView params={params()} />, fakeApi({ split: through("2026-11-18") }), { platform: "tiktok" });
    const line = await screen.findByTestId("sa-through-kpis");
    expect(line).not.toHaveClass("sa-fresh--stale");
  });

  it("turns amber when more than 2 days old", async () => {
    pinNow();
    renderWith(<TongQuanView params={params()} />, fakeApi({ split: through("2026-11-17") }), { platform: "tiktok" });
    const line = await screen.findByTestId("sa-through-kpis");
    expect(line).toHaveClass("sa-fresh--stale");
    expect(screen.getByTestId("sa-through-channels")).toHaveClass("sa-fresh--stale");
  });

  it("Phân tích: amber past 2 days, plain at 2", async () => {
    pinNow();
    const view = metricView({ metric: "gmv", data_through: { channels: "2026-11-17", products: "2026-11-18" } });
    renderWith(<PhanTichPageView params={params("metric=gmv")} />, fakeApi({ metricView: view }), { platform: "tiktok" });
    expect(await screen.findByTestId("pt-through-channels")).toHaveClass("sa-fresh--stale");
    expect(screen.getByTestId("pt-through-products")).not.toHaveClass("sa-fresh--stale");
  });

  it("a Shopee shop is unchanged: an old day is never amber", async () => {
    pinNow();
    renderWith(<TongQuanView params={params()} />, fakeApi({ split: through("2026-11-10") }), { platform: "shopee" });
    const line = await screen.findByTestId("sa-through-kpis");
    expect(line).toHaveTextContent(/^Số liệu đến 10\/11$/);
    expect(line).not.toHaveClass("sa-fresh--stale");
  });
});
