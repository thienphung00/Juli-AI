import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ShopReportState } from "../../lib/shop-report/shop-report-context";

/** Owner #135 (30/11): a Shopee shop's `/` goes straight to Tổng quan, never the TikTok onboarding strip or the empty report box. */
const replace = vi.fn();
let state: ShopReportState = { status: "anonymous", envelope: null };
vi.mock("next/navigation", () => ({ useRouter: () => ({ replace, push: vi.fn() }) }));
vi.mock("../../lib/shop-report/shop-report-context", () => ({ useShopReport: () => ({ state }) }));
vi.mock("../home/signed-in-home", () => ({ SignedInHome: () => <div data-testid="signed-in-home" /> }));
vi.mock("../demo-landing", () => ({ DemoLanding: () => <div data-testid="landing" /> }));

const { HomePageClient } = await import("../home-page-client");

const original = globalThis.fetch;
const platform = (p: "tiktok" | "shopee") => {
  globalThis.fetch = vi.fn(async () => new Response(JSON.stringify({ platform: p }), { status: 200 })) as unknown as typeof fetch;
};
const shop = (id: string): ShopReportState => ({ status: "loading", token: "t", shop: { id, name: "Shop" } });

beforeEach(() => {
  replace.mockReset();
  window.history.replaceState(null, "", "/");
});
afterEach(() => {
  globalThis.fetch = original;
});

describe("/ for a signed-in shop", () => {
  it("a Shopee shop lands on /tong-quan and never sees the signed-in Home", async () => {
    platform("shopee");
    state = shop("s1");
    render(<HomePageClient />);
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/tong-quan"));
    expect(screen.queryByTestId("signed-in-home")).toBeNull();
  });

  it("a Shopee shop is sent on even with the TikTok ?adr108=1 switch (the switch is TikTok's only)", async () => {
    window.history.replaceState(null, "", "/?adr108=1");
    platform("shopee");
    state = shop("s2");
    render(<HomePageClient />);
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/tong-quan"));
    expect(screen.queryByTestId("signed-in-home")).toBeNull();
  });

  it("a TikTok shop is unchanged: sent to /tong-quan, and ?adr108=1 keeps its Home", async () => {
    platform("tiktok");
    state = shop("t1");
    const first = render(<HomePageClient />);
    await waitFor(() => expect(replace).toHaveBeenCalledWith("/tong-quan"));
    first.unmount();
    replace.mockReset();
    window.history.replaceState(null, "", "/?adr108=1");
    state = shop("t2");
    render(<HomePageClient />);
    expect(await screen.findByTestId("signed-in-home")).toBeInTheDocument();
    expect(replace).not.toHaveBeenCalled();
  });

  it("a visitor without a shop gets the landing", () => {
    state = { status: "anonymous", envelope: null };
    render(<HomePageClient />);
    expect(screen.getByTestId("landing")).toBeInTheDocument();
    expect(replace).not.toHaveBeenCalled();
  });
});
