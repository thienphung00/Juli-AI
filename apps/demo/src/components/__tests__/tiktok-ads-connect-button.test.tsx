import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  ADS_CONNECT_START_PATH,
  ADS_STATUS_PATH,
  type AdsStatus,
  fetchAdsStatus,
  formatSyncDay,
  startAdsConnect,
} from "../../lib/tiktok-ads-connect-client";
import {
  ADS_CONNECT_LABEL,
  ADS_CONNECTED_LABEL,
  ADS_FAILED_COPY,
  ADS_RECONNECT_LABEL,
  OpsTikTokAdsStatusLine,
  TikTokAdsConnectButton,
} from "../tiktok-ads-connect-button";

/** R0-tiktok-ads (R0.T8): the seller's ads connect button and the Ops status line. Synthetic. */

const SHOP = "00000000-0000-4000-8000-000000000001";
const status = (over: Partial<AdsStatus>): AdsStatus => ({
  status: "not_connected",
  advertiser_count: 0,
  last_sync_day: null,
  connected_at: null,
  ...over,
});

afterEach(cleanup);

describe("tiktok-ads-connect-client", () => {
  it("sends the bearer token and the active shop, never builds the URL", async () => {
    const fetchImpl = vi.fn(async () => new Response(JSON.stringify({ authorize_url: "https://x.test/a" })));
    const out = await startAdsConnect("tok", SHOP, fetchImpl as unknown as typeof fetch);
    expect(out.authorize_url).toBe("https://x.test/a");
    const [path, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(path).toBe(ADS_CONNECT_START_PATH);
    expect(init.headers).toMatchObject({ Authorization: "Bearer tok", "X-Shop-Id": SHOP });
    expect(init.cache).toBe("no-store");
  });

  it("raises the status code on a refused status read", async () => {
    const fetchImpl = vi.fn(async () => new Response(JSON.stringify({ detail: "x" }), { status: 403 }));
    await expect(fetchAdsStatus("tok", SHOP, fetchImpl as unknown as typeof fetch)).rejects.toMatchObject({
      status: 403,
    });
    expect((fetchImpl.mock.calls[0] as unknown as [string])[0]).toBe(ADS_STATUS_PATH);
  });

  it("formats the sync day as dd/mm/yyyy", () => {
    expect(formatSyncDay("2026-12-14")).toBe("14/12/2026");
    expect(formatSyncDay(null)).toBeNull();
  });
});

describe("TikTokAdsConnectButton", () => {
  it("offers to connect when no grant exists and navigates to the server's URL", async () => {
    const navigate = vi.fn();
    const startConnect = vi.fn(async () => ({ authorize_url: "https://x.test/a" }));
    render(
      <TikTokAdsConnectButton
        accessToken="tok"
        loadStatus={async () => status({})}
        navigate={navigate}
        shopId={SHOP}
        startConnect={startConnect}
      />,
    );
    const cta = await screen.findByRole("button", { name: ADS_CONNECT_LABEL });
    fireEvent.click(cta);
    await waitFor(() => expect(navigate).toHaveBeenCalledWith("https://x.test/a"));
    expect(startConnect).toHaveBeenCalledWith("tok", SHOP);
  });

  it("shows connected with the last synced day and no button", async () => {
    render(
      <TikTokAdsConnectButton
        accessToken="tok"
        loadStatus={async () => status({ status: "connected", advertiser_count: 1, last_sync_day: "2026-12-14" })}
        navigate={vi.fn()}
        shopId={SHOP}
      />,
    );
    expect(await screen.findByTestId("tiktok-ads-connected")).toHaveTextContent(`${ADS_CONNECTED_LABEL} · 14/12/2026`);
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("asks to reconnect a grant in error", async () => {
    render(
      <TikTokAdsConnectButton
        accessToken="tok"
        loadStatus={async () => status({ status: "error" })}
        navigate={vi.fn()}
        shopId={SHOP}
      />,
    );
    expect(await screen.findByRole("button", { name: ADS_RECONNECT_LABEL })).toBeInTheDocument();
  });

  it("asks to reconnect a grant TikTok rejected (needs_reauth)", async () => {
    render(
      <TikTokAdsConnectButton
        accessToken="tok"
        loadStatus={async () => status({ status: "needs_reauth" })}
        navigate={vi.fn()}
        shopId={SHOP}
      />,
    );
    expect(await screen.findByRole("button", { name: ADS_RECONNECT_LABEL })).toBeInTheDocument();
  });

  it("says so when the start fails, without the server's detail", async () => {
    render(
      <TikTokAdsConnectButton
        accessToken="tok"
        loadStatus={async () => status({})}
        navigate={vi.fn()}
        shopId={SHOP}
        startConnect={async () => {
          throw new Error("operator vocabulary");
        }}
      />,
    );
    fireEvent.click(await screen.findByRole("button", { name: ADS_CONNECT_LABEL }));
    expect(await screen.findByRole("alert")).toHaveTextContent(ADS_FAILED_COPY);
  });
});

describe("OpsTikTokAdsStatusLine", () => {
  it("is a read-only line with the status and the last sync day", async () => {
    const loadStatus = vi.fn(async () => status({ status: "connected", last_sync_day: "2026-12-13" }));
    render(<OpsTikTokAdsStatusLine loadStatus={loadStatus} shopId={SHOP} />);
    expect(await screen.findByTestId("ops-tiktok-ads-status")).toHaveTextContent(
      "Quảng cáo TikTok: Đã kết nối · Đồng bộ gần nhất 13/12/2026",
    );
    expect(screen.queryByRole("button")).toBeNull();
    expect(loadStatus).toHaveBeenCalledTimes(1);
  });

  it("reads a rejected grant as needing a reconnect", async () => {
    render(
      <OpsTikTokAdsStatusLine loadStatus={async () => status({ status: "needs_reauth" })} shopId={SHOP} />,
    );
    expect(await screen.findByTestId("ops-tiktok-ads-status")).toHaveTextContent(
      "Quảng cáo TikTok: Cần kết nối lại",
    );
  });

  it("renders nothing on a Shopee shop (D399: no TikTok name on Shopee shops)", async () => {
    const loadStatus = vi.fn(async () => status({ status: "not_tiktok" }));
    const { container } = render(<OpsTikTokAdsStatusLine loadStatus={loadStatus} shopId={SHOP} />);
    await waitFor(() => expect(loadStatus).toHaveBeenCalledTimes(1));
    await act(async () => {});
    expect(screen.queryByTestId("ops-tiktok-ads-status")).toBeNull();
    expect(container).toBeEmptyDOMElement();
  });

  it("reads not connected and error", async () => {
    render(<OpsTikTokAdsStatusLine loadStatus={async () => status({})} shopId={SHOP} />);
    expect(await screen.findByTestId("ops-tiktok-ads-status")).toHaveTextContent("Chưa kết nối");
    cleanup();
    render(
      <OpsTikTokAdsStatusLine
        loadStatus={async () => {
          throw new Error("x");
        }}
        shopId={SHOP}
      />,
    );
    expect(await screen.findByTestId("ops-tiktok-ads-status")).toHaveTextContent("Lỗi kết nối");
  });
});
