import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { JuliCardData } from "@juli/contracts";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AUTH_SESSION_STORAGE_KEY } from "../supabase-auth";
import type { NavPlatform } from "../app-navigation";
import { channelSplit, fakeApi, kolSection } from "../shopee-analytics/__tests__/fixtures";
import type { CardGroup, CardGroupPlan } from "../ops/types";
import type { ShopRules } from "../quyet-dinh/types";
import { RulesEditor } from "../../components/quyet-dinh/rules-editor";
import { PlatformLabels } from "../platform-labels";
import { CardBlock } from "../../components/juli/card-block";
import { OpsCardGroups } from "../../components/ops/ops-card-groups";
import { OpsOverview } from "../../components/ops/ops-overview";
import { OpsShopSettings } from "../../components/ops/ops-shop-settings";
import { ME, OVERVIEW, SETTINGS, SHOP_ID } from "../../components/ops/__tests__/fixtures";
import { PhanTichPageView } from "../../components/shopee-analytics/phan-tich-view";
import { TongQuanView } from "../../components/shopee-analytics/tong-quan";
import { params, renderWith } from "../../components/shopee-analytics/__tests__/harness";

/**
 * D399: one per-platform label table. No TikTok stream / channel / platform names on a Shopee shop and no
 * Shopee wording on a TikTok shop, on the seller screens and the Ops screens that take a shop.
 */

vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  usePathname: () => "/ops",
  useSearchParams: () => new URLSearchParams(),
}));

/** What the other platform's shop must never read. Case-sensitive on purpose: Shopee says "Live", TikTok "LIVE". */
const FOREIGN: Record<NavPlatform, RegExp> = {
  tiktok: /Shopee|Seller Centre|Kênh Người Bán|Dịch vụ hiển thị|DVHT|Trang shop|Trung tâm Người bán/,
  shopee: /TikTok|\bLIVE\b|Tab cửa hàng|GMV Max|Seller Center\b/,
};
const PLATFORMS: readonly NavPlatform[] = ["tiktok", "shopee"];

function leaks(platform: NavPlatform, text: string): string[] {
  const re = new RegExp(FOREIGN[platform].source, "g");
  return [...text.matchAll(re)].map((m) => m[0]);
}
function expectClean(platform: NavPlatform, text: string | null) {
  expect(leaks(platform, text ?? "")).toEqual([]);
}

beforeEach(() => {
  window.localStorage.setItem(AUTH_SESSION_STORAGE_KEY, JSON.stringify({ accessToken: "t", tokenType: "bearer" }));
});
afterEach(cleanup);

const CARD: JuliCardData = {
  draft_ref: "d_leak",
  kind: "ads_budget",
  kind_vi: "Đổi ngân sách ngày",
  title_vi: "Đổi ngân sách ngày",
  versions: [],
  recommendation_vi: "Juli gợi ý đổi ngân sách.",
  steps_vi: ["Mở trang quảng cáo.", "Bấm Lưu."],
};

const PLAN: CardGroupPlan = {
  weeks: 2,
  sigma_week: 0.15,
  n_treated: 4,
  n_control: 2,
  floor: { pooled_pct: 10.1, difference_pct: 21.4 },
  needed_per_arm: null,
  have_before: {
    treated: { impressions: 1, clicks: 1, orders: 560, gmv: 112_000_000, orders_net: 530, gmv_net: 101_500_000 },
    control: { impressions: 1, clicks: 1, orders: 280, gmv: 56_000_000, orders_net: 270, gmv_net: 52_300_000 },
  },
  have_window: ["2026-10-02", "2026-10-15"],
  revenue_basis: "net",
};
const GROUP = {
  id: "g9",
  key: "aov|pack_option|total",
  label: "AOV · Quy cách mới · tất cả kênh",
  metric: "aov",
  lever: "pack_option",
  channel: "total",
  launched_on: "2026-10-16",
  release_on: "2026-10-30",
  seed: 777,
  status: "measured",
  treated: 4,
  control: 2,
  members: [],
  verdict: null,
  seller_sentence: null,
  design: { source: "ops", reason: null, guard: true, created_by: "ops@app-juli.com" },
  plan: PLAN,
} as unknown as CardGroup;

const unset = { value: null, set_by: null, set_by_user_id: null, set_at: null };
const RULES: ShopRules = {
  stability_band: {},
  product_cost: {},
  max_discount_pct: {},
  min_margin_pct: null,
  max_open_cards: { ...unset, value: 30 },
  auto_levers: { ...unset, value: ["title"] },
  protected_terms: { ...unset, value: [] },
  band_metrics: ["ctr"],
  listing_levers: ["title", "description", "attributes", "image"],
  sku_cost: {},
  default_gross_margin_pct: null,
  default_max_discount_pct: null,
  program_fee_pct: null,
  joins_platform_campaigns: null,
  platform_campaign_note: null,
  target_roas: null,
  gmv_max_daily_budget: null,
  live_schedule: null,
  weekdays: ["mon", "tue", "wed", "thu", "fri", "sat", "sun"],
};

describe("D399: the label table", () => {
  it("has the same keys on both platforms", () => {
    expect(Object.keys(PlatformLabels.tiktok).sort()).toEqual(Object.keys(PlatformLabels.shopee).sort());
  });
});

describe.each(PLATFORMS)("D399: a %s shop never reads the other platform's words", (platform) => {
  it("Tổng quan", async () => {
    const { container } = renderWith(<TongQuanView params={params()} />, fakeApi({ split: channelSplit() }), { platform });
    await screen.findByTestId("sa-channels");
    expectClean(platform, container.textContent);
  });

  it("Phân tích", async () => {
    // KOL channel names are the marketplace's own data (`channel_label`), so each shop gets its own.
    const kol = kolSection();
    const own = platform === "tiktok" ? ["Video", "LIVE"] : ["Shopee Video", "Shopee Live"];
    const rows = kol.rows.map((r, i) => ({ ...r, channel: own[i % 2]!, channel_label: own[i % 2]! }));
    const { container } = renderWith(<PhanTichPageView params={params()} />, fakeApi({ kolSection: { ...kol, rows } }), { platform });
    await waitFor(() => expect(container.textContent?.length).toBeGreaterThan(40));
    expectClean(platform, container.textContent);
  });

  it("Juli: a draft card's steps", () => {
    const { container } = render(<CardBlock card={CARD} onDismiss={vi.fn()} onSend={vi.fn()} platform={platform} readOnly={false} />);
    expectClean(platform, container.textContent);
  });

  it("Ops: Cài đặt shop", async () => {
    const page = { ...SETTINGS, shop: { ...SETTINGS.shop, platform } };
    const api = {
      settings: vi.fn(async () => page),
      putSettings: vi.fn(async () => ({ settings: page.settings })),
      resetSettings: vi.fn(async () => ({ settings: page.settings })),
      invite: vi.fn(async () => ({ data: {} as never, email_sent: true, accept_url: null })),
    };
    const { container } = render(<OpsShopSettings api={api} me={ME} shopId={SHOP_ID} />);
    await screen.findByRole("heading", { name: "Mỹ phẩm Thảo Nhi · Cài đặt shop" });
    expectClean(platform, container.textContent);
  });

  it("Quy tắc", () => {
    render(<RulesEditor fixedSetBy="team" onDelete={vi.fn()} onSave={vi.fn()} platform={platform} rules={RULES} />);
    // GMV Max is TikTok's own product: a TikTok shop keeps it, so only Shopee's scan applies to it.
    expectClean(platform, (screen.getByTestId("rules-editor").textContent ?? "").replace(/GMV Max/g, platform === "tiktok" ? "" : "GMV Max"));
  });

  it("Ops: Huỷ kết nối", async () => {
    const overview = { ...OVERVIEW, shops: OVERVIEW.shops.map((s) => ({ ...s, platform })) };
    render(<OpsOverview api={{ overview: async () => overview, disconnect: vi.fn() }} me={ME} />);
    await screen.findAllByTestId("ops-shop-row");
    fireEvent.click(screen.getAllByRole("button", { name: "Huỷ kết nối" })[0]);
    expectClean(platform, within(screen.getByRole("dialog")).getByRole("list").textContent);
  });

  it("Ops: Nhóm thử nghiệm", async () => {
    render(<OpsCardGroups load={vi.fn(async () => ({ enabled: true, groups: [GROUP] }))} platform={platform} shopId={SHOP_ID} />);
    await screen.findAllByTestId("ops-group");
    expectClean(platform, screen.getByTestId("ops-groups").textContent);
  });
});
