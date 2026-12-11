import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { JuliCardData } from "@juli/contracts";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { AUTH_SESSION_STORAGE_KEY } from "../supabase-auth";
import { resolveTab } from "../quyet-dinh/copy";
import { createSampleQdClients } from "../quyet-dinh/sample-clients";
import { fakeReco, summaryOf, voucherCard } from "../shopee-decisions/__tests__/fixtures";
import { lifecycleStates } from "../shopee-decisions/__tests__/measure-lifecycle-fixtures";
import type { ExecutionCard } from "../shopee-decisions/types";
import { storeActiveShop } from "../shop-session";
import { storeAuthSession } from "../supabase-auth";
import type { NavPlatform } from "../app-navigation";
import { channelSplit, fakeApi, kolSection, product } from "../shopee-analytics/__tests__/fixtures";
import type { CardGroup, CardGroupPlan } from "../ops/types";
import type { ShopRules } from "../quyet-dinh/types";
import { RulesEditor } from "../../components/quyet-dinh/rules-editor";
import { PlatformLabels } from "../platform-labels";
import { resolveMeasureTab, type QdQuery } from "../../components/quyet-dinh/quyet-dinh-view";
import { SampleQuyetDinh } from "../../components/quyet-dinh/sample-quyet-dinh";
import { DecisionsView } from "../../components/shopee-decisions/decisions-view";
import { SettingsPageClient } from "../../components/quyet-dinh/settings-rules";
import { renderReco } from "../../components/shopee-decisions/__tests__/harness";
import { CardBlock } from "../../components/juli/card-block";
import { OpsCardGroups } from "../../components/ops/ops-card-groups";
import { OpsOverview } from "../../components/ops/ops-overview";
import { OpsShopSettings } from "../../components/ops/ops-shop-settings";
import { ME, OVERVIEW, SETTINGS, SHOP_ID } from "../../components/ops/__tests__/fixtures";
import { PhanTichPageView } from "../../components/shopee-analytics/phan-tich-view";
import { ProductListView } from "../../components/shopee-analytics/product-list";
import { ProductPageView } from "../../components/shopee-analytics/product-page";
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

/** KOL channel names are the marketplace's own data (`channel_label`), so each shop gets its own. */
function ownKolSection(platform: NavPlatform) {
  const kol = kolSection();
  const own = platform === "tiktok" ? ["Video", "LIVE"] : ["Shopee Video", "Shopee Live"];
  return { ...kol, rows: kol.rows.map((r, i) => ({ ...r, channel: own[i % 2]!, channel_label: own[i % 2]! })) };
}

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
    const { container } = renderWith(<PhanTichPageView params={params()} />, fakeApi({ kolSection: ownKolSection(platform) }), { platform });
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

describe.each(PLATFORMS)("D399 part 2: a %s shop's product screens", (platform) => {
  it("Sản phẩm: the product list", async () => {
    const { container } = renderWith(<ProductListView params={params()} />, fakeApi(), { platform });
    await waitFor(() => expect(container.textContent?.length).toBeGreaterThan(40));
    expectClean(platform, container.textContent);
  });

  it.each(["hs", "ng", "kl", "kw", "cp", "ls", "dx"])("Sản phẩm: the product page, sub-tab %s", async (tab) => {
    const { container } = renderWith(<ProductPageView id="BEP-S5" params={params(`tab=${tab}&cmp=1`)} />, fakeApi({ product: product() }), { platform });
    await screen.findByTestId("sa-hero");
    await waitFor(() => expect(container.textContent?.length).toBeGreaterThan(200));
    expectClean(platform, container.textContent);
  });
});



/**
 * Quyết định / Thực hiện / Đo lường. The two platforms have two screen sets, picked by decisions-page-client.tsx
 * (`platform === "shopee"` → Shopee card screens; everything else → the Quyết định screens): each set is rendered
 * for its own platform and scanned for the other platform's words.
 */
const execCard = (over: Partial<ExecutionCard>): ExecutionCard => ({
  card_id: "c1", code: "JC-2611-0001", title: "Tiêu đề đưa găng tay sinh học lên đầu", family: "listing", family_label: "Listing · Tiêu đề", change_kind: "title", product_id: "P1",
  state: "cho_dien", completed: 1, bad: null, fields: { filled: 0, total: 1 }, jobs: { total: 1, filled: 0, saved: 0, failed: 0 }, noun: "tiêu đề", not_seen: false, mismatch: null,
  executed_at: null, verified_at: null, measure_start: null, measure_days: null, open_job: null, ...over,
});

function qdQuery(href: string): QdQuery {
  const q = new URLSearchParams(href.split("?")[1] ?? "");
  return { tab: resolveTab(q.get("tab")), run: q.get("run"), rulesOpen: false, measureTab: resolveMeasureTab(q.get("moc")) };
}

describe("D399 part 2: a Shopee shop's Quyết định, Thực hiện and Đo lường", () => {
  it.each([
    ["Đề xuất", ""],
    ["Thực hiện", "tab=thuc-hien"],
    ["Đo lường", "tab=do-luong"],
  ])("%s", async (_name, query) => {
    const execution = {
      platform: "shopee" as const,
      connector: { version: "0.3.18", last_check_at: "2026-11-13T09:05:00", connected: true, seller_centre_open: true },
      cards: [execCard({}), execCard({ card_id: "d", state: "lech", completed: 3, bad: 3, mismatch: { field: "daily_budget", observed: 100000, expected: 80000 } })],
      counts: {},
    };
    const list = { platform: "shopee" as const, xep_theo: "diem", queue: "all", cards: [summaryOf(voucherCard())], counts: { family: {}, section: {}, total: 1 } };
    const { container } = renderReco(<DecisionsView params={new URLSearchParams(query)} />, { ...fakeReco({ execution, measurements: lifecycleStates() }), list: async () => list as never });
    await screen.findByTestId("sd-tabs");
    await waitFor(() => expect(container.textContent?.length).toBeGreaterThan(200));
    expectClean("shopee", container.textContent);
  });
});

describe("D399 part 2: a TikTok shop's Quyết định, Thực hiện and Đo lường", () => {
  it.each([
    ["Đề xuất", "/decisions"],
    ["Đang thực hiện", "/decisions?tab=dang-thuc-hien"],
    ["Đo lường", "/decisions?tab=do-luong"],
  ])("%s", async (_name, href) => {
    const { container } = render(<SampleQuyetDinh clients={createSampleQdClients({ stepMs: 0 })} onNavigate={vi.fn()} query={qdQuery(href)} />);
    await waitFor(() => expect(container.textContent?.length).toBeGreaterThan(200));
    expectClean("tiktok", container.textContent);
  });
});

describe.each(PLATFORMS)("D399 part 2: a %s shop's other shared analytics views and Cài đặt", (platform) => {
  it.each(["cap=san-pham", "cach=tb", "ky=7n"])("Tổng quan: %s", async (query) => {
    const { container } = renderWith(<TongQuanView params={params(query)} />, fakeApi({ split: channelSplit() }), { platform });
    await screen.findByTestId("sa-channels");
    expectClean(platform, container.textContent);
  });

  it.each(["tab=kol", "metric=gmv", "metric=orders&channel=organic_live", "metric=ctr"])("Phân tích: %s", async (query) => {
    const { container } = renderWith(<PhanTichPageView params={params(query)} />, fakeApi({ kolSection: ownKolSection(platform) }), { platform });
    await waitFor(() => expect(container.textContent?.length).toBeGreaterThan(40));
    expectClean(platform, container.textContent);
  });

  it.each([["rules", ""], ["privacy", "?tab=quyen-rieng-tu"]])("Cài đặt: %s tab", async (_tab, query) => {
    window.localStorage.clear();
    window.history.replaceState(null, "", `/settings${query}`);
    vi.stubGlobal("fetch", vi.fn(async (input: string) => new Response(JSON.stringify(input === "/v1/shops/me" ? { platform } : { detail: "none" }), { status: input === "/v1/shops/me" ? 200 : 404 })));
    storeAuthSession({ accessToken: "tok", refreshToken: null, expiresIn: 3600, tokenType: "bearer" });
    storeActiveShop({ id: `leak-${platform}-${query}`, name: "Shop Một" });
    const { container } = render(<SettingsPageClient />);
    await screen.findByRole("tab", { name: "Quy tắc" });
    await waitFor(() => expect(container.textContent?.length).toBeGreaterThan(60));
    vi.unstubAllGlobals();
    // the Shopee-only tabs (Thông số shop, Loại trừ, Đề xuất kế hoạch, Juli Connector) are single-platform: guarded by `restricted` in settings-rules.tsx
    expect(screen.queryByRole("tab", { name: "Juli Connector" }) === null).toBe(platform === "tiktok");
    expectClean(platform, container.textContent);
  });
});
