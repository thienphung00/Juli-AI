import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { storeActiveShop } from "../../lib/shop-session";
import {
  SHOPEE_API_START_PATH,
  SHOPEE_API_STATUS_PATH,
  type ShopeeApiAppStatus,
  type ShopeeApiStatus,
  fetchShopeeApiStatus,
  formatGrantEnd,
  startShopeeApiConnect,
} from "../../lib/shopee-api-connect-client";
import { storeAuthSession } from "../../lib/supabase-auth";
import { SettingsPageClient } from "../quyet-dinh/settings-rules";
import {
  AMS_TERMS_LINK_LABEL,
  SHOPEE_API_CONNECT_LABEL,
  SHOPEE_API_EXPIRED_BADGE,
  SHOPEE_API_EXPIRES_SOON_BADGE,
  SHOPEE_API_FAILED_COPY,
  SHOPEE_API_RECONNECT_LABEL,
  ShopeeApiConnect,
} from "../shopee-api-connect";

/** SAPI-U1 (connect): U1–U6. Synthetic data; the response shape is C1's `ShopeeStatus`. */

const SHOP = "00000000-0000-4000-8000-000000000001";
const row = (over: Partial<ShopeeApiAppStatus>): ShopeeApiAppStatus => ({
  app: "erp",
  label: "Cửa hàng",
  required: true,
  configured: true,
  state: "not_connected",
  grant_expires_at: null,
  expires_soon: false,
  expired: false,
  terms_pending: false,
  ...over,
});
const status = (apps: ShopeeApiAppStatus[], environment = "sandbox"): ShopeeApiStatus => ({ environment, apps });
const all = (over: Partial<Record<"erp" | "ads" | "ams", Partial<ShopeeApiAppStatus>>> = {}, environment = "sandbox") =>
  status([
    row({ app: "erp", label: "Cửa hàng", required: true, ...over.erp }),
    row({ app: "ads", label: "Quảng cáo", required: false, ...over.ads }),
    row({ app: "ams", label: "Tiếp thị liên kết", required: false, ...over.ams }),
  ], environment);

afterEach(cleanup);

describe("shopee-api-connect-client", () => {
  it("reads C1's status shape with bearer and shop headers", async () => {
    const body = all({ erp: { state: "connected", grant_expires_at: "2027-06-01T00:00:00" } });
    const fetchImpl = vi.fn(async () => new Response(JSON.stringify(body)));
    const out = await fetchShopeeApiStatus("tok", SHOP, fetchImpl as unknown as typeof fetch);
    expect(out.apps.map((a) => [a.app, a.label])).toEqual([
      ["erp", "Cửa hàng"],
      ["ads", "Quảng cáo"],
      ["ams", "Tiếp thị liên kết"],
    ]);
    const [path, init] = fetchImpl.mock.calls[0] as unknown as [string, RequestInit];
    expect(path).toBe(SHOPEE_API_STATUS_PATH);
    expect(init.headers).toMatchObject({ Authorization: "Bearer tok", "X-Shop-Id": SHOP });
  });

  it("treats an answer without the app list as a failed read", async () => {
    const fetchImpl = vi.fn(async () => new Response(JSON.stringify({ shop: 1 })));
    await expect(fetchShopeeApiStatus("tok", SHOP, fetchImpl as unknown as typeof fetch)).rejects.toBeInstanceOf(Error);
  });

  it("starts with the app in the query and never builds the Shopee URL", async () => {
    const fetchImpl = vi.fn(async () => new Response(JSON.stringify({ authorize_url: "https://x.test/a" })));
    const out = await startShopeeApiConnect("tok", SHOP, "ams", fetchImpl as unknown as typeof fetch);
    expect(out.authorize_url).toBe("https://x.test/a");
    expect((fetchImpl.mock.calls[0] as unknown as [string])[0]).toBe(`${SHOPEE_API_START_PATH}?app=ams`);
  });

  it("raises the status code on a refused read", async () => {
    const fetchImpl = vi.fn(async () => new Response(JSON.stringify({ detail: "x" }), { status: 503 }));
    await expect(fetchShopeeApiStatus("tok", SHOP, fetchImpl as unknown as typeof fetch)).rejects.toMatchObject({ status: 503 });
  });

  it("formats the end as dd/mm/yyyy", () => {
    expect(formatGrantEnd("2027-06-01T00:00:00")).toBe("01/06/2027");
    expect(formatGrantEnd(null)).toBeNull();
  });

  it("converts to Vietnam time: 16:59Z is the same day, 17:00Z and 20:00Z the next", () => {
    expect(formatGrantEnd("2027-06-01T16:59:00")).toBe("01/06/2027");
    expect(formatGrantEnd("2027-06-01T17:00:00")).toBe("02/06/2027");
    expect(formatGrantEnd("2027-06-01T20:00:00")).toBe("02/06/2027");
    expect(formatGrantEnd("2027-12-31T20:00:00")).toBe("01/01/2028");
    expect(formatGrantEnd("2027-06-01T20:00:00Z")).toBe("02/06/2027");
  });

  it("is null for a value that is not a date", () => {
    expect(formatGrantEnd("not a date")).toBeNull();
    expect(formatGrantEnd(null)).toBeNull();
  });
});

describe("ShopeeApiConnect", () => {
  const mount = (loadStatus: () => Promise<ShopeeApiStatus>, extra: Record<string, unknown> = {}) =>
    render(<ShopeeApiConnect accessToken="tok" loadStatus={loadStatus} navigate={vi.fn()} shopId={SHOP} {...extra} />);

  it("U1: three rows with the server's labels, one status request", async () => {
    const load = vi.fn(async () => all());
    mount(load);
    expect(await screen.findByText("Cửa hàng")).toBeInTheDocument();
    expect(screen.getByText("Quảng cáo")).toBeInTheDocument();
    expect(screen.getByText("Tiếp thị liên kết")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: SHOPEE_API_CONNECT_LABEL })).toHaveLength(3);
    expect(load).toHaveBeenCalledTimes(1);
  });

  it("U2: a connected row shows the end date and no button; expires_soon adds the badge", async () => {
    mount(async () =>
      all({
        erp: { state: "connected", grant_expires_at: "2027-06-01T00:00:00" },
        ads: { state: "connected", grant_expires_at: "2026-12-21T20:00:00", expires_soon: true },
      }),
    );
    expect(await screen.findByTestId("shopee-api-state-erp")).toHaveTextContent("01/06/2027");
    expect(screen.queryByTestId("shopee-api-soon-erp")).toBeNull();
    expect(screen.getByTestId("shopee-api-state-ads")).toHaveTextContent("22/12/2026");
    expect(screen.getByTestId("shopee-api-soon-ads")).toHaveTextContent(SHOPEE_API_EXPIRES_SOON_BADGE);
    expect(screen.queryByTestId("shopee-api-cta-erp")).toBeNull();
  });

  it("A4: an expired grant shows Đã hết hạn instead of Sắp hết hạn", async () => {
    mount(async () =>
      all({
        erp: { state: "connected", grant_expires_at: "2026-12-20T00:00:00", expired: true },
        ads: { state: "connected", grant_expires_at: "2026-12-26T00:00:00", expires_soon: true },
      }),
    );
    expect(await screen.findByTestId("shopee-api-expired-erp")).toHaveTextContent(SHOPEE_API_EXPIRED_BADGE);
    expect(screen.queryByTestId("shopee-api-soon-erp")).toBeNull();
    expect(screen.getByTestId("shopee-api-soon-ads")).toHaveTextContent(SHOPEE_API_EXPIRES_SOON_BADGE);
    expect(screen.queryByTestId("shopee-api-expired-ads")).toBeNull();
  });

  it.each(["needs_reauth", "revoked"] as const)("U3: %s shows Kết nối lại", async (state) => {
    mount(async () => all({ erp: { state } }));
    expect(await screen.findByRole("button", { name: SHOPEE_API_RECONNECT_LABEL })).toBeInTheDocument();
  });

  it("U3: the button starts that app and navigates to the server's URL", async () => {
    const navigate = vi.fn();
    const startConnect = vi.fn(async () => ({ authorize_url: "https://shopee.test/auth" }));
    mount(async () => all(), { navigate, startConnect });
    fireEvent.click(await screen.findByTestId("shopee-api-cta-ads"));
    await waitFor(() => expect(navigate).toHaveBeenCalledWith("https://shopee.test/auth"));
    expect(startConnect).toHaveBeenCalledWith("tok", SHOP, "ads");
  });

  it("U3: a failed start says so, without the server's detail", async () => {
    mount(async () => all(), { startConnect: async () => Promise.reject(new Error("secret detail")) });
    fireEvent.click(await screen.findByTestId("shopee-api-cta-erp"));
    expect(await screen.findByRole("alert")).toHaveTextContent(SHOPEE_API_FAILED_COPY);
    expect(screen.queryByText(/secret detail/)).toBeNull();
  });

  it("U4: terms_pending shows the Seller Centre step with a link on the affiliate row only", async () => {
    mount(async () => all({ ams: { state: "connected", terms_pending: true } }, "live"));
    const step = await screen.findByTestId("shopee-api-ams-terms");
    expect(step).toHaveTextContent("Kênh Marketing › Tiếp thị liên kết");
    expect(screen.getByRole("link", { name: AMS_TERMS_LINK_LABEL })).toHaveAttribute("href", expect.stringContaining("https://"));
  });

  it("U2: a sandbox grant with terms pending shows the step text and no link", async () => {
    mount(async () => all({ ams: { state: "connected", terms_pending: true } }, "sandbox"));
    const step = await screen.findByTestId("shopee-api-ams-terms");
    expect(step).toHaveTextContent("Kênh Marketing › Tiếp thị liên kết");
    expect(screen.queryByRole("link", { name: AMS_TERMS_LINK_LABEL })).toBeNull();
  });

  it("U4: no terms step otherwise", async () => {
    mount(async () => all({ ams: { state: "connected" } }));
    await screen.findByTestId("shopee-api-state-ams");
    expect(screen.queryByTestId("shopee-api-ams-terms")).toBeNull();
  });

  it("U6: a failed status call shows a retry, and the retry reloads", async () => {
    const load = vi.fn().mockRejectedValueOnce(new Error("down")).mockResolvedValueOnce(all());
    mount(load);
    fireEvent.click(await screen.findByTestId("shopee-api-retry"));
    expect(await screen.findByText("Cửa hàng")).toBeInTheDocument();
    expect(load).toHaveBeenCalledTimes(2);
  });
});

describe("the mount on Cài đặt (U5)", () => {
  let requests: string[];
  function stubShop(platform: "tiktok" | "shopee", statusOk = true) {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string) => {
        requests.push(input);
        if (input === "/v1/shops/me") return new Response(JSON.stringify({ platform }), { status: 200 });
        if (input === SHOPEE_API_STATUS_PATH && statusOk) return new Response(JSON.stringify(all()), { status: 200 });
        return new Response(JSON.stringify({ detail: "not here" }), { status: 404 });
      }),
    );
  }
  beforeEach(() => {
    window.localStorage.clear();
    window.sessionStorage.clear();
    window.history.replaceState(null, "", "/settings");
    requests = [];
    storeAuthSession({ accessToken: "tok", refreshToken: null, expiresIn: 3600, tokenType: "bearer" });
  });
  afterEach(() => vi.unstubAllGlobals());

  it("a Shopee shop gets the rows, from one status request", async () => {
    storeActiveShop({ id: "shopee-mount-1", name: "Shop Một" });
    stubShop("shopee");
    render(<SettingsPageClient />);
    expect(await screen.findByTestId("shopee-api-connect")).toBeInTheDocument();
    expect(requests.filter((r) => r === SHOPEE_API_STATUS_PATH)).toHaveLength(1);
  });

  it("a TikTok shop gets nothing and no status request", async () => {
    storeActiveShop({ id: "shopee-mount-2", name: "Shop Hai" });
    stubShop("tiktok");
    render(<SettingsPageClient />);
    await screen.findByRole("tab", { name: "Quy tắc" });
    expect(screen.queryByTestId("shopee-api-connect")).toBeNull();
    expect(requests).not.toContain(SHOPEE_API_STATUS_PATH);
  });

  it("a failing status call leaves Cài đặt rendered, with a retry", async () => {
    storeActiveShop({ id: "shopee-mount-3", name: "Shop Ba" });
    stubShop("shopee", false);
    render(<SettingsPageClient />);
    expect(await screen.findByTestId("shopee-api-retry")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Quy tắc" })).toBeInTheDocument();
  });
});
