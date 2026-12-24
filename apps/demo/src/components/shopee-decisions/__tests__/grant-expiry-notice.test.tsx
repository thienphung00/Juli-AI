import { cleanup, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GrantExpiryNoticeView, grantNotices } from "../grant-expiry-notice";
import { ThucHienView } from "../thuc-hien";
import { fakeReco } from "../../../lib/shopee-decisions/__tests__/fixtures";
import type { ShopeeApiAppStatus, ShopeeApiStatus } from "../../../lib/shopee-api-connect-client";
import { storeAuthSession } from "../../../lib/supabase-auth";
import { renderReco } from "./harness";

const LABEL = { erp: "Cửa hàng", ads: "Quảng cáo", ams: "Tiếp thị liên kết" } as const;
const app = (a: "erp" | "ads" | "ams", over: Partial<ShopeeApiAppStatus> = {}): ShopeeApiAppStatus => ({
  app: a, label: LABEL[a], required: a === "erp", configured: true, state: "connected", grant_expires_at: null,
  expires_soon: false, expired: false, terms_pending: false, ...over,
});
const status = (...apps: ShopeeApiAppStatus[]): ShopeeApiStatus => ({ environment: "live", apps });

describe("grantNotices (pure)", () => {
  it("A1: a grant ending soon names the app and the VN date; far, null-end and not connected show nothing", () => {
    const lines = grantNotices(status(
      app("erp", { grant_expires_at: "2026-12-31T05:00:00", expires_soon: true }),
      app("ads", { grant_expires_at: "2027-06-01T00:00:00" }),
      app("ams", { state: "not_connected" }),
    ));
    expect(lines.map((l) => l.text)).toEqual(["Kết nối Shopee (Cửa hàng) hết hạn ngày 31/12/2026."]);
    expect(grantNotices(status(app("erp", { expires_soon: true })))).toEqual([]);
    expect(grantNotices(null)).toEqual([]);
  });

  it("A1: the date is the Vietnam date (UTC 20:00 is already the next day)", () => {
    const [line] = grantNotices(status(app("erp", { grant_expires_at: "2026-12-30T20:00:00", expires_soon: true })));
    expect(line?.text).toContain("31/12/2026");
  });

  it("A2: several apps, soonest first; an expired grant reads đã hết hạn", () => {
    const lines = grantNotices(status(
      app("erp", { grant_expires_at: "2026-12-30T00:00:00", expires_soon: true }),
      app("ads", { grant_expires_at: "2026-12-26T00:00:00", expires_soon: true }),
      app("ams", { grant_expires_at: "2026-12-20T00:00:00", expired: true }),
    ));
    expect(lines.map((l) => l.app)).toEqual(["ams", "ads", "erp"]);
    expect(lines[0]?.text).toBe("Kết nối Shopee (Tiếp thị liên kết) đã hết hạn ngày 20/12/2026.");
    expect(lines[0]?.tone).toBe("expired");
  });
});

describe("GrantExpiryNoticeView", () => {
  afterEach(cleanup);
  it("A1/A2: one role=status demo-notice line per app, each linking to Cài đặt", () => {
    renderReco(<GrantExpiryNoticeView status={status(
      app("erp", { grant_expires_at: "2026-12-31T05:00:00", expires_soon: true }),
      app("ads", { grant_expires_at: "2026-12-26T05:00:00", expires_soon: true }),
    )} />, fakeReco({}));
    const lines = screen.getAllByRole("status");
    expect(lines).toHaveLength(2);
    expect(lines[0]).toHaveTextContent("Kết nối Shopee (Quảng cáo) hết hạn ngày 26/12/2026. Kết nối lại ›");
    expect(lines[0]).toHaveClass("demo-notice");
    expect(screen.getAllByRole("link", { name: "Kết nối lại ›" })[0]).toHaveAttribute("href", "/settings");
  });
  it("nothing when no grant ends soon", () => {
    const { container } = renderReco(<GrantExpiryNoticeView status={status(app("erp"))} />, fakeReco({}));
    expect(container).toBeEmptyDOMElement();
  });
});

describe("Thực hiện shows the notice", () => {
  afterEach(() => {
    cleanup();
    window.localStorage.clear();
  });
  const reco = () => fakeReco({ execution: { platform: "shopee", connector: { version: "0.3.18", last_check_at: null, connected: true, seller_centre_open: false }, cards: [], counts: {} } });

  it("A1: the notice sits above the tab body once the status answers", async () => {
    storeAuthSession({ accessToken: "tok", refreshToken: null, expiresIn: 3600, tokenType: "bearer" });
    const loadGrants = vi.fn().mockResolvedValue(status(app("erp", { grant_expires_at: "2026-12-31T05:00:00", expires_soon: true })));
    renderReco(<ThucHienView loadGrants={loadGrants} />, reco());
    expect(await screen.findByTestId("grant-notice-erp")).toHaveTextContent("hết hạn ngày 31/12/2026");
    expect(loadGrants).toHaveBeenCalledTimes(1);
    expect(loadGrants).toHaveBeenCalledWith("tok", "shop-1");
    await screen.findByTestId("sd-thuc-hien");
  });

  it("A5: a failed status call shows no notice and no error, and the tab still renders", async () => {
    storeAuthSession({ accessToken: "tok", refreshToken: null, expiresIn: 3600, tokenType: "bearer" });
    const loadGrants = vi.fn().mockRejectedValue(new Error("boom"));
    renderReco(<ThucHienView loadGrants={loadGrants} />, reco());
    await screen.findByTestId("sd-thuc-hien");
    await waitFor(() => expect(loadGrants).toHaveBeenCalled());
    expect(screen.queryByTestId("grant-notice-erp")).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("makes no status call for Ops or a read-only view", async () => {
    storeAuthSession({ accessToken: "tok", refreshToken: null, expiresIn: 3600, tokenType: "bearer" });
    const loadGrants = vi.fn().mockResolvedValue(status());
    renderReco(<ThucHienView loadGrants={loadGrants} />, reco(), { shopKey: "ops:s1", readOnly: true });
    await screen.findByTestId("sd-thuc-hien");
    expect(loadGrants).not.toHaveBeenCalled();
  });
});
