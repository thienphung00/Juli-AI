import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { fakeApi, kolSection, metricView } from "../../lib/shopee-analytics/__tests__/fixtures";
import { ShopeeHostProvider, type ShopeeHost } from "../../lib/shopee-analytics/context";
import { sellerLinks } from "../../lib/shopee-analytics/links";
import { ShopeeApiError } from "../../lib/shopee-analytics/client";
import { fakeReco, JOURNEY_VERIFIED, detailOf, summaryOf, voucherCard } from "../../lib/shopee-decisions/__tests__/fixtures";
import type { PickerProduct } from "../../lib/shopee-decisions/builder-api";
import { initialForms } from "../../lib/shopee-decisions/builder-p92";
import type { RecoApi } from "../../lib/shopee-decisions/client";
import { RecoHostProvider } from "../../lib/shopee-decisions/context";
import type { MeasurementCard } from "../../lib/shopee-decisions/types";
import { fetchReviewerMe } from "../../lib/reviewer/api-client";
import { guideCopy } from "../../lib/reviewer/guide-copy";
import {
  StaticReviewerProvider,
  isAgentCardApproveOff,
  isLivePinReviewer,
  isReadOnlyPinReviewer,
} from "../../lib/reviewer/mode";
import type { ReviewerRecord } from "../../lib/reviewer/session";
import { clearAllCaches } from "../../lib/cache/store";
import { storeActiveShop } from "../../lib/shop-session";
import { AUTH_SESSION_STORAGE_KEY, storeAuthSession } from "../../lib/supabase-auth";
import { createSampleQdClients } from "../../lib/quyet-dinh/sample-clients";
import { SettingsPageClient } from "../quyet-dinh/settings-rules";
import { RulesEditor } from "../quyet-dinh/rules-editor";
import { REAL_QD_CLIENTS, SignedInQuyetDinh, type QdClients } from "../quyet-dinh/signed-in-quyet-dinh";
import { SellerViewProvider } from "../seller-view-context";
import { PhanTichPageView } from "../shopee-analytics/phan-tich-view";
import { readOnlyPinHost } from "../shopee-analytics/hosts";
import { hostOf } from "../shopee-decisions/__tests__/harness";
import { DescPanel } from "../shopee-decisions/builder-p92/panels-listing";
import { CardPage } from "../shopee-decisions/card-page";
import { DoLuongView } from "../shopee-decisions/do-luong";
import { ProposalsTab } from "../shopee-decisions/product-proposals";
import { ThucHienView } from "../shopee-decisions/thuc-hien";
import { ReviewerGuide } from "../reviewer/reviewer-guide";
import { ReviewerGuideProvider } from "../../lib/reviewer/guide-context";

/**
 * batch-1201 s3: what a partner reviewer sees on each of the three pins (the Shopee sample shop, the
 * writable TikTok sandbox, a masked read-only shop), and that a seller's screens are unchanged.
 * Synthetic data only.
 */

vi.mock("next/navigation", () => ({
  usePathname: () => "/decisions",
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));

const BASE = { platform: "shopee", expiresAt: "2099-01-01T00:00:00Z" } as const;
const SAMPLE: ReviewerRecord = { ...BASE, mode: "sample", agentCardApprove: false };
const SANDBOX: ReviewerRecord = { ...BASE, mode: "sandbox", writesEnabled: true, agentCardApprove: true };
const MASKED: ReviewerRecord = { ...BASE, mode: "masked", agentCardApprove: false };

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

const mount = (reviewer: ReviewerRecord | null, ui: ReactElement) => render(<StaticReviewerProvider reviewer={reviewer}>{ui}</StaticReviewerProvider>);
const button = (name: string | RegExp) => screen.queryByRole("button", { name });

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.history.replaceState(null, "", "/settings");
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("the three pins", () => {
  it("live = the sample shop or the writable sandbox; read-only = every other pinned shop", () => {
    expect([SAMPLE, SANDBOX, MASKED, null].map(isLivePinReviewer)).toEqual([true, true, false, false]);
    expect([SAMPLE, SANDBOX, MASKED, null].map(isReadOnlyPinReviewer)).toEqual([false, false, true, false]);
    expect(isReadOnlyPinReviewer({ ...BASE, mode: "sandbox", writesEnabled: false })).toBe(true);
    expect(isReadOnlyPinReviewer({ ...BASE, sample: true })).toBe(false);
  });

  it("reads agent_card_approve from /v1/reviewer/me; Duyệt is off only where it would call the approve route", async () => {
    const result = await fetchReviewerMe("t", async () =>
      json({ reviewer: true, platform: "shopee", expires_at: null, shop: { id: "s", name: "Dữ liệu mẫu" }, mode: "sample", agent_card_approve: false }),
    );
    expect(result.status === "reviewer" && result.me.agentCardApprove).toBe(false);
    expect([SAMPLE, SANDBOX, MASKED, null].map(isAgentCardApproveOff)).toEqual([true, false, false, false]);
  });
});

// -- U2 -------------------------------------------------------------------------------

describe("U2 · Cài đặt → Quyền riêng tư for a partner account", () => {
  const requests: { url: string; method: string; shop: string | undefined }[] = [];
  beforeEach(() => {
    requests.length = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: string, init?: RequestInit) => {
        const headers = (init?.headers ?? {}) as Record<string, string>;
        requests.push({ url: input, method: init?.method ?? "GET", shop: headers["X-Shop-Id"] });
        if (input === "/v1/shops/me") return json({ platform: "shopee" });
        if (input === "/v1/me/export") return new Response("{}", { status: 200 });
        return json({ detail: "not here" }, 404);
      }),
    );
    URL.createObjectURL = vi.fn(() => "blob:x");
    URL.revokeObjectURL = vi.fn();
    storeAuthSession({ accessToken: "tok", refreshToken: null, expiresIn: 3600, tokenType: "bearer" });
    storeActiveShop({ id: "pin-1", name: "Shop" });
  });

  it.each([
    ["sample", SAMPLE, ["Quy tắc", "Thông số shop", "Loại trừ sản phẩm", "Đề xuất kế hoạch", "Cửa sổ phân tích", "Quyền riêng tư"]],
    ["sandbox", SANDBOX, ["Quy tắc", "Cửa sổ phân tích", "Quyền riêng tư"]],
  ])("%s pin: the download block only, sent with the selected shop", async (_name, reviewer, tabs) => {
    mount(reviewer, <SettingsPageClient />);
    await userEvent.click(await screen.findByRole("tab", { name: "Quyền riêng tư" }));
    expect(screen.getAllByRole("tab").map((tab) => tab.textContent)).toEqual(tabs);
    expect(screen.queryByRole("switch")).toBeNull();
    expect(button("Xoá tài khoản")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Tải dữ liệu của tôi" }));
    await waitFor(() => expect(requests.filter((r) => r.url === "/v1/me/export")).toEqual([{ url: "/v1/me/export", method: "GET", shop: "pin-1" }]));
    expect(requests.some((r) => r.url === "/v1/me/privacy")).toBe(false);
  });

  it("masked pin: the rules only, even from the privacy link", async () => {
    window.history.replaceState(null, "", "/settings?tab=quyen-rieng-tu");
    mount(MASKED, <SettingsPageClient />);
    expect(await screen.findByRole("heading", { name: "Quy tắc do bạn đặt" })).toBeInTheDocument();
    expect(screen.queryByRole("tab")).toBeNull();
    expect(button("Tải dữ liệu của tôi")).toBeNull();
    expect(requests.some((r) => r.url.startsWith("/v1/me/"))).toBe(false);
  });
});

// -- U1 -------------------------------------------------------------------------------

describe("U1 · the rules editor on a read-only pin", () => {
  it("keeps the fields and shows no Lưu / Thêm / Bỏ đặt; a seller keeps them", async () => {
    const rules = await createSampleQdClients({ stepMs: 0 }).fetchRules({ token: "t", shopId: "s" });
    const editor = <RulesEditor onDelete={vi.fn()} onSave={vi.fn()} platform="tiktok" rules={rules} />;
    const view = render(
      <SellerViewProvider hideRefused readOnly>
        {editor}
      </SellerViewProvider>,
    );
    expect(screen.getAllByRole("textbox").length).toBeGreaterThan(0);
    for (const name of ["Lưu", "Thêm", "Bỏ đặt"]) expect(screen.queryAllByRole("button", { name })).toHaveLength(0);
    view.unmount();
    render(editor);
    expect(screen.getAllByRole("button", { name: "Lưu" }).length).toBeGreaterThan(0);
    expect(screen.getAllByRole("button", { name: "Thêm" }).length).toBeGreaterThan(0);
  });
});

describe("U1 / U5 · Đề xuất (TikTok cards)", () => {
  async function deXuat(reviewer: ReviewerRecord | null) {
    const sample = createSampleQdClients({ stepMs: 0 });
    const clients: QdClients = {
      ...REAL_QD_CLIENTS,
      fetchDecisions: sample.fetchDecisions,
      fetchRules: sample.fetchRules,
      fetchRuns: vi.fn().mockResolvedValue([]),
      fetchQuestions: vi.fn().mockResolvedValue([]),
    };
    mount(reviewer, <SignedInQuyetDinh clients={clients} onNavigate={vi.fn()} platform="tiktok" query={{ tab: "de-xuat", run: null, rulesOpen: false }} shop={{ id: "s", name: "Shop" }} token="t" />);
    return (await screen.findAllByTestId("recommendation-card"))[0]!;
  }

  it("masked pin: Duyệt (the simulation) stays; Từ chối, Sửa quy tắc and the group Duyệt are gone", async () => {
    const card = await deXuat(MASKED);
    expect(within(card).getByRole("button", { name: "Duyệt" })).toBeInTheDocument();
    expect(button("Từ chối")).toBeNull();
    expect(button("Sửa quy tắc")).toBeNull();
    expect(button("Sửa")).toBeNull();
    expect(button(/^Duyệt \d+ thẻ$/)).toBeNull();
  });

  it("sample pin with agent_card_approve false: no Duyệt on a card or a group", async () => {
    await deXuat(SAMPLE);
    expect(button("Duyệt")).toBeNull();
    expect(button(/^Duyệt \d+ thẻ$/)).toBeNull();
  });

  it.each([
    ["the sandbox pin", SANDBOX],
    ["a seller", null],
  ])("%s keeps Duyệt", async (_name, reviewer) => {
    const card = await deXuat(reviewer);
    expect(within(card).getByRole("button", { name: "Duyệt" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sửa quy tắc" })).toBeInTheDocument();
  });
});

describe("U1 · Tổng quan / Phân tích / Sản phẩm on a read-only pin", () => {
  const seller: ShopeeHost = {
    api: { ...fakeApi({ metricView: metricView(), kolSection: kolSection() }), marketScope: { base: "/v1/demo/shopee", token: "t", shopId: "s" } },
    builder: {} as ShopeeHost["builder"],
    stock: {} as ShopeeHost["stock"],
    links: sellerLinks,
    platform: "shopee",
    shopKey: "s",
  };

  it("the host drops the Excel download, builder, stock switch, market price and cost import", () => {
    const host = readOnlyPinHost(seller);
    expect([host.api.exportTongQuan, host.api.marketScope, host.builder, host.stock]).toEqual([undefined, undefined, undefined, undefined]);
    expect([host.readOnly, host.noBuilder]).toEqual([true, true]);
  });

  it("Phân tích offers no Tự tạo ›; a seller's does", async () => {
    const page = (host: ShopeeHost) => (
      <ShopeeHostProvider host={host}>
        <PhanTichPageView params={new URLSearchParams()} />
      </ShopeeHostProvider>
    );
    const view = render(page(readOnlyPinHost(seller)));
    await screen.findByTestId("pt-kol");
    await screen.findByTestId("pt-products");
    expect(screen.queryAllByRole("link", { name: "Tự tạo ›" })).toHaveLength(0);
    view.unmount();
    render(page(seller));
    expect((await screen.findAllByRole("link", { name: "Tự tạo ›" })).length).toBeGreaterThan(0);
  });

  it("Sản phẩm › Đề xuất has no + Tự tạo phương án on a read-only pin; the sample pin and a seller keep it", () => {
    const tab = <ProposalsTab builderHref="/b" cards={[]} historyHref="/h" links={sellerLinks} reco={fakeReco()} />;
    for (const [reviewer, shown] of [[MASKED, false], [SAMPLE, true], [null, true]] as const) {
      mount(reviewer, tab);
      expect(screen.queryByTestId("sp-builder") !== null).toBe(shown);
      cleanup();
    }
  });
});

// -- U3 / U4 --------------------------------------------------------------------------

describe("U3 · Thực hiện: board sync and the Connector re-check", () => {
  const board = { reset: vi.fn(), previewImport: vi.fn(), commitImport: vi.fn(), importStatus: vi.fn().mockResolvedValue(null) };
  it.each([
    ["sample", SAMPLE, true, false],
    ["sandbox", SANDBOX, false, false],
    ["masked", MASKED, false, false],
    ["seller", null, true, true],
  ])("%s: board %s, Đối chiếu ngay %s", async (_name, reviewer, boardShown, recheck) => {
    const reco = { ...fakeReco(), board } as unknown as RecoApi;
    mount(
      reviewer,
      <RecoHostProvider host={hostOf(reco)}>
        <ThucHienView />
      </RecoHostProvider>,
    );
    await screen.findByTestId("sd-thuc-hien");
    expect(screen.queryByTestId("sd-board") !== null).toBe(boardShown);
    expect(button("Đối chiếu ngay") !== null).toBe(recheck);
  });
});

describe("U4 · the Connector fill buttons follow connector-fill for a partner account", () => {
  beforeEach(() => window.localStorage.setItem(AUTH_SESSION_STORAGE_KEY, JSON.stringify({ accessToken: "t", tokenType: "bearer" })));

  async function openRevert(reviewer: ReviewerRecord | null, enabled: boolean) {
    const fetchImpl = vi.fn(async (url: string) => json({ data: String(url).includes("connector-fill") ? { enabled } : { enabled, jobs: [] } }));
    vi.stubGlobal("fetch", fetchImpl);
    const reco = Object.assign(fakeReco({ detail: detailOf(voucherCard(), { status: "executed", journey: JOURNEY_VERIFIED }) }), { revertFill: vi.fn() });
    mount(
      reviewer,
      <RecoHostProvider host={hostOf(reco)}>
        <CardPage from={null} id="card-voucher" />
      </RecoHostProvider>,
    );
    await userEvent.click(await screen.findByRole("button", { name: "Hoàn tác" }));
    return fetchImpl;
  }

  it("enabled: false hides Hoàn tác: điền lại", async () => {
    const fetchImpl = await openRevert(MASKED, false);
    await waitFor(() => expect(fetchImpl.mock.calls.some((c) => String(c[0]) === "/v1/demo/connector-fill")).toBe(true));
    expect(screen.queryByTestId("sd-revert-fill")).toBeNull();
    expect(screen.queryByTestId("sd-reverted-manual")).toBeNull();
    expect(screen.getByTestId("sd-reverted-confirm")).toBeInTheDocument();
  });

  it("the flag decides: enabled true shows it", async () => {
    await openRevert(MASKED, true);
    expect(await screen.findByTestId("sd-revert-fill")).toBeInTheDocument();
  });

  it("a seller keeps it, and the flag is not asked for", async () => {
    const fetchImpl = await openRevert(null, false);
    expect(screen.getByTestId("sd-revert-fill")).toBeInTheDocument();
    expect(fetchImpl.mock.calls.some((c) => String(c[0]).includes("connector-fill"))).toBe(false);
  });
});

describe("AI description draft on the sample shop (#181)", () => {
  const ctx = (draftDescription: () => Promise<unknown>) =>
    ({ product: { item_id: "1001", name: "Sản phẩm thử" } as unknown as PickerProduct, variations: [], products: [], api: { draftDescription }, outcome: null }) as never;
  const panel = (draftDescription: () => Promise<unknown>) => <DescPanel ctx={ctx(draftDescription)} form={initialForms().description_first_line} set={() => undefined} />;
  const drafted = () => Promise.resolve({ drafts: [{ first_line: "Dòng đầu", chars: 8 }], max_chars: 500 });
  const spent = () => Promise.reject(new ShopeeApiError(403, "sample_llm_quota", "Dữ liệu mẫu: đã dùng lượt viết lại bằng AI cho sản phẩm này"));

  it("goes once the one draft came back, and once the server says it is used up", async () => {
    mount(SAMPLE, panel(drafted));
    await userEvent.click(screen.getByTestId("p2-desc-draft"));
    await screen.findByTestId("p2-desc-drafts");
    expect(screen.queryByTestId("p2-desc-draft")).toBeNull();
    cleanup();
    mount(SAMPLE, panel(spent));
    await userEvent.click(screen.getByTestId("p2-desc-draft"));
    expect(await screen.findByRole("alert")).toHaveTextContent("đã dùng lượt viết lại bằng AI");
    expect(screen.queryByTestId("p2-desc-draft")).toBeNull();
  });

  it("stays for a seller", async () => {
    mount(null, panel(drafted));
    await userEvent.click(screen.getByTestId("p2-desc-draft"));
    await screen.findByTestId("p2-desc-drafts");
    expect(screen.getByTestId("p2-desc-draft")).toBeInTheDocument();
  });
});

// -- U6 -------------------------------------------------------------------------------

describe("U6 · the in-app guide per pin", () => {
  const pins = [
    { id: "s-1", name: "Dữ liệu mẫu", mode: "sample" as const, writesEnabled: false },
    { id: "sbx-1", name: "SANDBOX_VN", mode: "sandbox" as const, writesEnabled: true },
  ];

  it("an account with the sample shop reads the sample guide on both of its pins", () => {
    storeAuthSession({ accessToken: "a.b.c", refreshToken: null, expiresIn: 3600, tokenType: "bearer" });
    for (const reviewer of [{ ...SAMPLE, shops: pins }, { ...SANDBOX, shops: pins }]) {
      mount(reviewer, (
        <ReviewerGuideProvider>
          <ReviewerGuide />
        </ReviewerGuideProvider>
      ));
      expect(screen.getByRole("heading", { name: guideCopy(true).title })).toBeInTheDocument();
      cleanup();
      window.localStorage.clear();
    }
  });

  it("step links open the screens the pins have", () => {
    const hrefs = (sample: boolean) => guideCopy(sample).steps.map((s) => s.href);
    const rest = ["/decisions?tab=de-xuat", null, "/tong-quan", "/decisions?tab=de-xuat", "/decisions?tab=do-luong", "/decisions?tab=do-luong"];
    expect(hrefs(true)).toEqual(["/tong-quan", "/phan-tich", ...rest]);
    expect(hrefs(false)).toEqual(["/tong-quan", "/phan-tich", ...rest]);
    expect(guideCopy(true, true).steps[3]!.body).toContain("Chuyển sang Shop sandbox TikTok");
  });
});

// -- U8 -------------------------------------------------------------------------------

describe("U8 · Đo lường follow-up", () => {
  const reco = (detail = detailOf(voucherCard()), measurements?: unknown) => fakeReco({ detail, ...(measurements ? { measurements: measurements as never } : {}) });
  const shown = (ui: ReactElement, api: RecoApi) => render(<RecoHostProvider host={hostOf(api)}>{ui}</RecoHostProvider>);

  it("a card nobody approved reads Giá trị của thẻ; an approved one Giá trị đã duyệt", async () => {
    shown(<CardPage from={null} id="card-voucher" />, reco(detailOf(voucherCard(), { status: "expired" })));
    expect(await screen.findByTestId("sd-inputs")).toHaveTextContent("Giá trị của thẻ");
    expect(screen.getByTestId("sd-inputs")).not.toHaveTextContent("Giá trị đã duyệt");
    cleanup();
    // useResource is stale-while-revalidate and both renders use the key s|card|card-voucher|0:
    // without this the second mount shows the first card (expired) until its refetch lands, and
    // findByTestId resolves on that stale element (the flake that failed the train gate twice).
    clearAllCaches();
    shown(<CardPage from={null} id="card-voucher" />, reco(detailOf(voucherCard(), { status: "approved" })));
    expect(await screen.findByTestId("sd-inputs")).toHaveTextContent("Giá trị đã duyệt");
  });

  it("Sản phẩm › Đề xuất opens an expired card from the closed line", () => {
    const expired = summaryOf(voucherCard({ id: "c-exp", code: "JC-2610-0009" }), { status: "expired", code: "JC-2610-0009" });
    render(<ProposalsTab builderHref="/b" cards={[expired]} historyHref="/h" links={sellerLinks} reco={fakeReco()} />);
    expect(screen.getByTestId("sp-expired-c-exp")).toHaveAttribute("href", sellerLinks.card("c-exp", "san-pham"));
  });

  it("an unmeasured row shows dashes, a reverted one says Đã hoàn tác", async () => {
    const row = (over: Partial<MeasurementCard>): MeasurementCard => ({
      card_id: "m1", code: "JC-2610-0001", title: "Thẻ", family: "voucher", family_label: "Mã Giảm Giá", change_kind: "min_spend_voucher",
      product_id: null, started: null, ends: null, days: 7, days_measured: null, done: false, verdict: "chua_ket_luan", impact_pct: null,
      lift: { p10: null, p50: null, p90: null }, metrics: [], partial: false, label: null, ...over,
    });
    shown(<DoLuongView />, reco(undefined, { platform: "shopee", cards: [row({}), row({ card_id: "m2", reverted: true })] }));
    expect(await screen.findByTestId("sd-dl-days-m1")).toHaveTextContent(/^—$/);
    expect(screen.getByTestId("sd-dl-m1")).toHaveTextContent("— – —");
    expect(screen.getByTestId("sd-dl-verdict-m1")).toHaveTextContent("Chưa kết luận");
    expect(screen.getByTestId("sd-dl-verdict-m2")).toHaveTextContent("Đã hoàn tác");
  });
});
