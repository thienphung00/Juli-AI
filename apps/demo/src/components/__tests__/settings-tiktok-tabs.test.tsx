import { render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { storeActiveShop } from "../../lib/shop-session";
import { storeAuthSession } from "../../lib/supabase-auth";
import { SettingsPageClient } from "../quyet-dinh/settings-rules";

/**
 * Owner #256: a TikTok shop's Cài đặt has no Thông số shop, Loại trừ sản phẩm or Đề xuất kế hoạch tab
 * (they stand on Shopee data and routes). A Shopee shop keeps them.
 */

const HIDDEN = ["Thông số shop", "Loại trừ sản phẩm", "Đề xuất kế hoạch"] as const;
let requests: string[];

function stubShop(platform: "tiktok" | "shopee") {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string) => {
      requests.push(input);
      if (input === "/v1/shops/me") return new Response(JSON.stringify({ platform }), { status: 200 });
      return new Response(JSON.stringify({ detail: "not here" }), { status: 404 });
    }),
  );
}

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.history.replaceState(null, "", "/settings");
  requests = [];
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function signIn(shopId: string) {
  storeAuthSession({ accessToken: "tok", refreshToken: null, expiresIn: 3600, tokenType: "bearer" });
  storeActiveShop({ id: shopId, name: "Shop Một" });
}

describe("the settings tabs by marketplace", () => {
  it("TikTok: only Quy tắc and Quyền riêng tư", async () => {
    stubShop("tiktok");
    signIn("settings-tiktok-1");
    render(<SettingsPageClient />);

    expect(await screen.findByRole("tab", { name: "Quy tắc" })).toHaveAttribute("aria-selected", "true");
    for (const name of HIDDEN) expect(screen.queryByRole("tab", { name })).toBeNull();
    expect(screen.queryByRole("tab", { name: "Juli Connector" })).toBeNull();
    expect(screen.getByRole("tab", { name: "Quyền riêng tư" })).toBeInTheDocument();
  });

  it.each(["thong-so-shop", "loai-tru-san-pham", "de-xuat-ke-hoach"])(
    "TikTok: an old ?tab=%s link shows the rules and calls no hidden route",
    async (query) => {
      window.history.replaceState(null, "", `/settings?tab=${query}`);
      stubShop("tiktok");
      signIn(`settings-tiktok-${query}`);
      render(<SettingsPageClient />);

      expect(await screen.findByRole("tab", { name: "Quy tắc" })).toHaveAttribute("aria-selected", "true");
      expect(screen.getByRole("heading", { name: "Quy tắc do bạn đặt" })).toBeInTheDocument();
      expect(requests.filter((r) => /shop-inputs|exclusions|planned/.test(r))).toEqual([]);
    },
  );

  it("Shopee keeps all of them", async () => {
    stubShop("shopee");
    signIn("settings-shopee-1");
    render(<SettingsPageClient />);

    await screen.findByRole("tab", { name: "Quy tắc" });
    for (const name of [...HIDDEN, "Juli Connector", "Quyền riêng tư"]) expect(screen.getByRole("tab", { name })).toBeInTheDocument();
  });

  it("an unreadable platform keeps only Quy tắc and Quyền riêng tư", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new Error("network down");
      }),
    );
    signIn("settings-unknown-1");
    render(<SettingsPageClient />);

    await screen.findByRole("tab", { name: "Quy tắc" });
    for (const name of HIDDEN) expect(screen.queryByRole("tab", { name })).toBeNull();
    expect(screen.queryByRole("tab", { name: "Juli Connector" })).toBeNull();
    expect(screen.getByRole("tab", { name: "Quyền riêng tư" })).toBeInTheDocument();
  });
});
