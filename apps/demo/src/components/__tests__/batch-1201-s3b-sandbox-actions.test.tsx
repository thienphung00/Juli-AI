import { validateAgentEvent, type AgentEvent, type DemoDecisionItem } from "@juli/contracts";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { uploadVideo } from "../../lib/content-analysis/api-client";
import { SAMPLE_ANALYSES } from "../../lib/content-analysis/sample";
import type { ContentAnalysis, ContentAnalysisClients } from "../../lib/content-analysis/types";
import { DemoDecisionApproveError } from "../../lib/decision-approve-error";
import { redraftContentScript } from "../../lib/quyet-dinh/api-client";
import { QdApiError } from "../../lib/quyet-dinh/client-types";
import type { ContentRunDetail, P10DecisionItem, QdRun } from "../../lib/quyet-dinh/p10-types";
import { SAMPLE_CONTENT_VIDEO, sampleContentDecision, sampleContentDetail } from "../../lib/quyet-dinh/sample-data";
import type { RunChanges, ShopRules } from "../../lib/quyet-dinh/types";
import { StaticReviewerProvider } from "../../lib/reviewer/mode";
import type { ReviewerRecord } from "../../lib/reviewer/session";
import { VideoAnalysis } from "../content-analysis/video-analysis";
import { REAL_QD_CLIENTS, SignedInQuyetDinh, type QdClients, type QdQuery } from "../quyet-dinh/signed-in-quyet-dinh";
import { SellerViewProvider } from "../seller-view-context";

/**
 * batch-1201 s3b (S3B-1, owner #177 / #181): on Juli's writable TikTok sandbox the partner account's
 * controls work as the seller's — every route here is admitted by `api/reviewer.py`. What the API
 * refuses (Hoàn tác on another's run, a used-up AI draft) is not offered again. Synthetic data only.
 */

vi.mock("next/navigation", () => ({
  usePathname: () => "/decisions",
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
}));

const BASE = { platform: "shopee", expiresAt: "2099-01-01T00:00:00Z" } as const;
const SANDBOX: ReviewerRecord = { ...BASE, mode: "sandbox", writesEnabled: true, agentCardApprove: true };
const SANDBOX_OFF: ReviewerRecord = { ...BASE, mode: "sandbox", agentCardApprove: false };
const MASKED: ReviewerRecord = { ...BASE, mode: "masked", agentCardApprove: false };
/** The sandbox partner and the shop's own seller get the same controls. */
const BOTH = [
  ["the sandbox partner", SANDBOX],
  ["a seller", null],
] as const;

const QUOTA = "Đã dùng lượt soạn bằng AI cho sản phẩm này";
const NOW = Date.parse("2026-10-10T02:00:00Z");
const RUN_ID = "11111111-1111-4111-8111-111111111111";
const AUTH = { token: "tok", shopId: "shop-1" };

const button = (name: string | RegExp) => screen.queryByRole("button", { name });

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
});

// -- fixtures -------------------------------------------------------------------------

function rules(): ShopRules {
  const unset = { value: null, set_by: null, set_by_user_id: null, set_at: null };
  return {
    stability_band: { ctr: { value: 3, set_by: "seller", set_by_user_id: "u", set_at: "2026-10-08T00:00:00Z" } },
    product_cost: {},
    max_discount_pct: {},
    min_margin_pct: null,
    max_open_cards: { ...unset, value: 30 },
    auto_levers: { ...unset, value: [] },
    protected_terms: { ...unset, value: [] },
    band_metrics: ["ctr"],
    listing_levers: ["title", "description"],
  } as ShopRules;
}

function listingCard(id: string): P10DecisionItem {
  return {
    id,
    title: "Tối ưu Sản phẩm 123",
    description: "",
    severity: "high",
    priority: 1,
    computed_at: null,
    surfaced_at: null,
    is_executable: true,
    recommendation: {
      source_kpi_ids: [],
      diagnosis: {
        version: "adr106-v1",
        as_of: "2026-10-09",
        rank: 1,
        status: "rule",
        status_label: "Theo quy tắc",
        stage: { code: "card", label: "Hiển thị → Lượt nhấp" },
        lever: { code: "title", label: "Tiêu đề", action: "Viết lại tiêu đề" },
        main_kpi: { key: "ctr", label: "CTR", value: "1,2 %" },
        trigger: { code: "below_median", gap: -0.3, sentence: "Thấp hơn trung vị shop" },
        channel_scope: "PRODUCT_CARD",
        recoverable_gmv_per_day: 70_000,
        product_title: "Sản phẩm 123",
        tiktok_product_id: "1729",
      },
      card: {
        seller_sku: null,
        seller_sku_more: 0,
        product_title: "Sản phẩm 123",
        workflow_label: "Tối ưu sản phẩm",
        updated_at: "2026-10-09T02:00:00Z",
        status: "pending",
        main_kpi: { key: "ctr", label: "CTR - Thẻ sản phẩm", current: 0.012, target: 0.015, unit: "ratio" },
        expected_gmv_per_month: 2_100_000,
        reason_short: "Ít người bấm vào sản phẩm",
        reason_full: "CTR thấp hơn trung vị shop.",
        tiktok_codes: [],
        lever: { code: "title", label: "Tiêu đề", executor: "juli" },
        change_fields: [{ field: "title", label: "Tiêu đề" }],
        before_after: [],
        gmv_method: null,
      },
    },
  } as unknown as P10DecisionItem;
}

function run(over: Partial<QdRun> = {}): QdRun {
  return {
    id: RUN_ID,
    status: "waiting_external",
    stop_reason: null,
    product_name: "Sản phẩm 123",
    created_at: "2026-10-09T03:00:00Z",
    completed_at: null,
    running_seconds_elapsed: 0,
    latest_narration: null,
    decision_summary: null,
    awaiting: null,
    ...over,
  } as QdRun;
}

function ev(seq: number, event_type: string, payload: Record<string, unknown>): AgentEvent {
  return validateAgentEvent({
    workflow_run_id: RUN_ID,
    sequence_number: seq,
    event_type,
    timestamp: `2026-10-09T03:01:${String(seq).padStart(2, "0")}Z`,
    payload,
    v: 1,
  });
}

const STARTED = ev(1, "workflow.started", { workflow_key: "optimize_product_2", product_ref: "p", prompt_version: "v3" });
const MANUAL_RUN: AgentEvent[] = [STARTED, ev(2, "workflow.status", { phase_narration: "Đang chờ bạn áp dụng trên Seller Center" })];
const WRITTEN_RUN: AgentEvent[] = [
  STARTED,
  ev(2, "tool.started", { tool_call_id: "w1", tool_name: "update_product_listing" }),
  ev(3, "tool.completed", { tool_call_id: "w1", tool_name: "update_product_listing", ok: true, summary: "Đã ghi" }),
  ev(4, "workflow.completed", { stop_reason: "final_response" }),
];

function sse(events: readonly AgentEvent[]): typeof fetch {
  return vi.fn(async () =>
    new Response(events.map((e) => `id: ${e.sequence_number}\nevent: ${e.event_type}\ndata: ${JSON.stringify(e)}\n\n`).join(""), {
      status: 200,
      headers: { "Content-Type": "text/event-stream" },
    }),
  ) as unknown as typeof fetch;
}

function changes(over: Partial<RunChanges> = {}): RunChanges {
  return { run_id: RUN_ID, reverts_run_id: null, changes: [], revert: { available: false, reason_code: null, message: null, runs: [] }, question: null, ...over };
}

const REVERTABLE = changes({
  changes: [{ field: "title", label: "Tiêu đề", before: "Cũ", after: "Mới", after_source: "juli", recorded_at: null }],
  revert: { available: true, reason_code: null, message: null, runs: [] },
});

function clients(over: Partial<QdClients> = {}): QdClients {
  return {
    ...REAL_QD_CLIENTS,
    fetchDecisions: vi.fn().mockResolvedValue([listingCard("card-1")] as unknown as DemoDecisionItem[]),
    approve: vi.fn().mockResolvedValue({ runId: RUN_ID }),
    reject: vi.fn().mockResolvedValue({ status: "rejected", cooldown_until: null }),
    fetchRuns: vi.fn().mockResolvedValue([]),
    fetchRules: vi.fn().mockResolvedValue(rules()),
    fetchChanges: vi.fn().mockResolvedValue(changes()),
    fetchQuestions: vi.fn().mockResolvedValue([]),
    fetchMeasurement: vi.fn().mockResolvedValue(null),
    fetchRunDetail: vi.fn().mockResolvedValue(null),
    fetchInstructions: vi.fn().mockResolvedValue({ steps: ["Bước một", "Bước hai"], deep_link: null, summary: "" }),
    confirm: vi.fn().mockResolvedValue({ decision: "approve", status: "accepted", celeryTaskId: "t" }),
    decline: vi.fn().mockResolvedValue({ status: "declined", cooldown_until: null }),
    startRevert: vi.fn().mockResolvedValue({ runId: "rev" }),
    dismissQuestion: vi.fn().mockResolvedValue(undefined),
    markApplied: vi.fn().mockResolvedValue(undefined),
    useContent: vi.fn().mockResolvedValue(undefined),
    redraftContent: vi.fn().mockResolvedValue(undefined),
    markPublished: vi.fn().mockResolvedValue(undefined),
    analysisClients: undefined,
    streamFetch: sse([]),
    ...over,
  };
}

function quyetDinh(reviewer: ReviewerRecord | null, query: Partial<QdQuery>, c: QdClients) {
  return render(
    <StaticReviewerProvider reviewer={reviewer}>
      <SignedInQuyetDinh
        clients={c}
        onNavigate={vi.fn()}
        platform="tiktok"
        query={{ tab: "de-xuat", run: null, rulesOpen: false, ...query }}
        shop={{ id: "shop-1", name: "Shop" }}
        token="tok"
      />
    </StaticReviewerProvider>,
  );
}

function contentDetail(stage: ContentRunDetail["stage"]): ContentRunDetail {
  const at = "2026-10-10T02:01:00Z";
  return sampleContentDetail(SAMPLE_CONTENT_VIDEO, {
    stage,
    version: 1,
    chosenVersion: stage === "publish" ? 1 : null,
    edited: false,
    stepAt: [at, at, at, stage === "publish" ? at : null, null, null],
  });
}

function contentRun(stage: "choice" | "publish", over: Partial<QdClients> = {}) {
  const card = sampleContentDecision(SAMPLE_CONTENT_VIDEO, NOW);
  const detail = contentDetail(stage);
  return {
    detail,
    c: clients({
      fetchDecisions: vi.fn().mockResolvedValue([card] as unknown as DemoDecisionItem[]),
      fetchRuns: vi.fn().mockResolvedValue([run({ decision_id: card.id, awaiting: stage === "choice" ? "content_choice" : "content_publish" })]),
      fetchRunDetail: vi.fn().mockResolvedValue({ content: detail }),
      ...over,
    }),
  };
}

// -- Đề xuất ---------------------------------------------------------------------------

describe("S3B-1 · Đề xuất", () => {
  it.each(BOTH)("%s: Từ chối sends the reason", async (_name, reviewer) => {
    const c = clients();
    quyetDinh(reviewer, {}, c);
    const card = await screen.findByTestId("recommendation-card");
    const reject = within(card).getByRole("button", { name: "Từ chối" });
    expect(reject).toBeEnabled();
    await userEvent.click(reject);
    await userEvent.click(screen.getByRole("radio", { name: "Tôi đang tự sửa sản phẩm này" }));
    await userEvent.click(screen.getByRole("button", { name: "Từ chối thẻ" }));
    await waitFor(() => expect(c.reject).toHaveBeenCalledWith(AUTH, "card-1", { reason_code: "editing_myself" }));
  });

  it.each(BOTH)("%s: Duyệt N thẻ and Sửa are enabled", async (_name, reviewer) => {
    quyetDinh(reviewer, {}, clients());
    await screen.findByTestId("recommendation-card");
    await waitFor(() => expect(screen.getByRole("button", { name: "Duyệt 1 thẻ" })).toBeEnabled());
    expect(screen.getByRole("button", { name: "Sửa" })).toBeEnabled();
  });

  it("a sandbox with writes off is a read-only pin: no write button, and no Duyệt", async () => {
    quyetDinh(SANDBOX_OFF, {}, clients());
    await screen.findByTestId("recommendation-card");
    for (const name of ["Duyệt", "Từ chối", "Sửa", "Sửa quy tắc", /^Duyệt \d+ thẻ$/]) expect(button(name)).toBeNull();
  });

  it("a used-up content draft: Duyệt goes and the server's sentence stays", async () => {
    const card = sampleContentDecision(SAMPLE_CONTENT_VIDEO, NOW);
    const refusal = new DemoDecisionApproveError(403, { code: "sandbox_llm_quota", cap: null, retryAt: null, message: QUOTA });
    const c = clients({ fetchDecisions: vi.fn().mockResolvedValue([card] as unknown as DemoDecisionItem[]), approve: vi.fn().mockRejectedValue(refusal) });
    quyetDinh(SANDBOX, {}, c);
    const shown = await screen.findByTestId("recommendation-card");
    await userEvent.click(within(shown).getByRole("button", { name: "Duyệt" }));
    expect(await within(shown).findByRole("alert")).toHaveTextContent(QUOTA);
    expect(within(shown).queryByRole("button", { name: "Duyệt" })).toBeNull();
    expect(within(shown).getByRole("button", { name: "Từ chối" })).toBeEnabled();
    expect(c.approve).toHaveBeenCalledTimes(1);
  });

  it("any other refusal keeps Duyệt", async () => {
    const c = clients({ approve: vi.fn().mockRejectedValue(new DemoDecisionApproveError(409)) });
    quyetDinh(SANDBOX, {}, c);
    const card = await screen.findByTestId("recommendation-card");
    await userEvent.click(within(card).getByRole("button", { name: "Duyệt" }));
    await within(card).findByRole("alert");
    expect(within(card).getByRole("button", { name: "Duyệt" })).toBeInTheDocument();
  });
});

// -- Đang thực hiện: content -----------------------------------------------------------

describe("S3B-1 · the content run", () => {
  const inScript = async () => within(await screen.findByTestId("content-script"));

  it.each(BOTH)("%s: Dùng kịch bản này sends the version", async (_name, reviewer) => {
    const { c } = contentRun("choice");
    quyetDinh(reviewer, { tab: "dang-thuc-hien", run: RUN_ID }, c);
    const use = (await inScript()).getByRole("button", { name: "Dùng kịch bản này" });
    expect(use).toBeEnabled();
    await userEvent.click(use);
    await waitFor(() => expect(c.useContent).toHaveBeenCalledWith(AUTH, RUN_ID, 1, null));
  });

  it.each(BOTH)("%s: Soạn lại asks for bản 2", async (_name, reviewer) => {
    const { c } = contentRun("choice");
    quyetDinh(reviewer, { tab: "dang-thuc-hien", run: RUN_ID }, c);
    await userEvent.click((await inScript()).getByRole("button", { name: "Soạn lại" }));
    await waitFor(() => expect(c.redraftContent).toHaveBeenCalledWith(AUTH, RUN_ID));
  });

  it.each(BOTH)("%s: Không thực hiện declines with the reason", async (_name, reviewer) => {
    const { c } = contentRun("choice");
    quyetDinh(reviewer, { tab: "dang-thuc-hien", run: RUN_ID }, c);
    await userEvent.click((await inScript()).getByRole("button", { name: "Không thực hiện" }));
    await userEvent.click(screen.getAllByRole("radio")[0]!);
    await userEvent.click(screen.getByRole("button", { name: "Đồng ý" }));
    await waitFor(() => expect(c.decline).toHaveBeenCalledWith(AUTH, RUN_ID, expect.objectContaining({ reason_code: expect.any(String) })));
  });

  it.each(BOTH)("%s: đã đăng reports the video", async (_name, reviewer) => {
    const { c, detail } = contentRun("publish");
    quyetDinh(reviewer, { tab: "dang-thuc-hien", run: RUN_ID }, c);
    const done = await screen.findByRole("button", { name: detail.wait!.done_label });
    expect(done).toBeEnabled();
    await userEvent.click(done);
    await waitFor(() => expect(c.markPublished).toHaveBeenCalledWith(AUTH, RUN_ID));
  });

  it("a used-up redraft: Soạn lại goes and the server's sentence stays", async () => {
    const { c } = contentRun("choice", { redraftContent: vi.fn().mockRejectedValue(new QdApiError(403, "sandbox_llm_quota", QUOTA)) });
    quyetDinh(SANDBOX, { tab: "dang-thuc-hien", run: RUN_ID }, c);
    const script = await inScript();
    await userEvent.click(script.getByRole("button", { name: "Soạn lại" }));
    expect(await script.findByRole("alert")).toHaveTextContent(QUOTA);
    expect(script.queryByRole("button", { name: "Soạn lại" })).toBeNull();
    expect(script.getByRole("button", { name: "Dùng kịch bản này" })).toBeEnabled();
    expect(c.redraftContent).toHaveBeenCalledTimes(1);
  });

  it("the client names a used-up redraft from the header", async () => {
    const fetchImpl = vi.fn(
      async () => new Response(JSON.stringify({ detail: QUOTA }), { status: 403, headers: { "X-Juli-Reviewer-Denied": "sandbox_llm_quota" } }),
    );
    await expect(redraftContentScript({ ...AUTH, fetchImpl: fetchImpl as unknown as typeof fetch }, RUN_ID)).rejects.toMatchObject({
      code: "sandbox_llm_quota",
      serverMessage: QUOTA,
    });
  });
});

// -- Đang thực hiện: Seller Center, Hoàn tác -------------------------------------------

describe("S3B-1 · the Seller Center guide", () => {
  const manual = () => clients({ fetchRuns: vi.fn().mockResolvedValue([run({ awaiting: "seller_action" })]), streamFetch: sse(MANUAL_RUN) });

  it.each(BOTH)("%s: Tôi đã áp dụng after the checklist", async (_name, reviewer) => {
    const c = manual();
    quyetDinh(reviewer, { tab: "dang-thuc-hien", run: RUN_ID }, c);
    const guide = await screen.findByTestId("seller-guide");
    await waitFor(() => expect(within(guide).getAllByRole("checkbox")).toHaveLength(2));
    for (const box of within(guide).getAllByRole("checkbox")) await userEvent.click(box);
    expect(within(guide).getByRole("button", { name: "Không áp dụng nữa" })).toBeEnabled();
    await userEvent.click(within(guide).getByRole("button", { name: "Tôi đã áp dụng" }));
    await waitFor(() => expect(c.markApplied).toHaveBeenCalledWith(AUTH, RUN_ID));
  });
});

describe("S3B-1 · Hoàn tác on a finished run", () => {
  const finished = (startedByViewer: boolean | null) =>
    clients({
      fetchRuns: vi.fn().mockResolvedValue([
        run({ status: "completed", stop_reason: "final_response", completed_at: "2026-10-09T03:05:00Z", simulated: false, started_by_viewer: startedByViewer }),
      ]),
      fetchChanges: vi.fn().mockResolvedValue(REVERTABLE),
      streamFetch: sse(WRITTEN_RUN),
    });

  it.each([
    ["the sandbox partner, on its own run", SANDBOX, true],
    ["a seller", null, null],
  ] as const)("%s: Hoàn tác is enabled", async (_name, reviewer, mine) => {
    quyetDinh(reviewer, { tab: "dang-thuc-hien", run: RUN_ID }, finished(mine));
    const done = await screen.findByTestId("run-done");
    await waitFor(() => expect(within(done).getByRole("button", { name: "Hoàn tác" })).toBeEnabled());
  });

  it("the sandbox partner gets no Hoàn tác on a run it did not start (the API answers 404)", async () => {
    const c = finished(false);
    quyetDinh(SANDBOX, { tab: "dang-thuc-hien", run: RUN_ID }, c);
    const done = await screen.findByTestId("run-done");
    await waitFor(() => expect(c.fetchChanges).toHaveBeenCalled());
    await act(async () => undefined);
    expect(within(done).queryByRole("button", { name: "Hoàn tác" })).toBeNull();
  });
});

describe("S3B-1 · Đo lường: Giữ thay đổi", () => {
  const asked = () =>
    clients({
      fetchRuns: vi.fn().mockResolvedValue([
        run({
          status: "completed",
          stop_reason: "final_response",
          completed_at: "2026-10-01T03:05:00Z",
          simulated: false,
          started_by_viewer: true,
          confirmed_write: { kind: "listing_edit", tiktok_id: "1", confirmed_at: "2026-10-01T03:05:00Z", discount_pct: null, fields: ["title"] },
        }),
      ]),
      fetchChanges: vi.fn().mockResolvedValue(REVERTABLE),
      fetchQuestions: vi.fn().mockResolvedValue([
        { id: "q-1", run_id: RUN_ID, status: "open", breaches: [{ metric: "ctr", impact_pct: -4.8, band_pct: 3 }], created_at: null, revert_run_id: null },
      ]),
    });

  it.each(BOTH)("%s: the question the API asks can be answered with Giữ thay đổi", async (_name, reviewer) => {
    const c = asked();
    quyetDinh(reviewer, { tab: "do-luong" }, c);
    const keep = await screen.findByRole("button", { name: "Giữ thay đổi" });
    expect(keep).toBeEnabled();
    await userEvent.click(keep);
    await waitFor(() => expect(c.dismissQuestion).toHaveBeenCalledWith(AUTH, "q-1"));
  });
});

// -- video upload ----------------------------------------------------------------------

describe("S3B-1 · Phân tích video upload within the draft allowance", () => {
  const queued: ContentAnalysis = { ...SAMPLE_ANALYSES.video, id: "a-1", result: null, status: "queued", status_label: "Đang chờ phân tích" };
  const fake = (over: Partial<ContentAnalysisClients> = {}): ContentAnalysisClients => ({
    sample: false,
    list: vi.fn(async () => []),
    get: vi.fn(async () => queued),
    upload: vi.fn(async () => ({ ...queued, status: "done" as const, status_label: "Đã phân tích" })),
    ...over,
  });
  const view = (reviewer: ReviewerRecord | null, c: ContentAnalysisClients) =>
    render(
      <StaticReviewerProvider reviewer={reviewer}>
        <SellerViewProvider readOnly={false}>
          <VideoAnalysis clients={c} target={{ kind: "video", runId: RUN_ID }} />
        </SellerViewProvider>
      </StaticReviewerProvider>,
    );
  const pick = async () => userEvent.upload(await screen.findByTestId("video-analysis-input"), new File(["abc"], "clip.mp4", { type: "video/mp4" }));

  it("the sandbox partner uploads once; the button goes once the draft is taken", async () => {
    const c = fake();
    view(SANDBOX, c);
    await screen.findByText(/Tải video của bạn lên/);
    await pick();
    await waitFor(() => expect(screen.getByTestId("video-analysis-status")).toHaveTextContent("Đã phân tích"));
    expect(c.upload).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("video-analysis-input")).toBeNull();
  });

  it("a used-up draft: the server's sentence, then no upload button", async () => {
    view(SANDBOX, fake({ upload: vi.fn(async () => Promise.reject(new QdApiError(403, "sandbox_llm_quota", QUOTA))) }));
    await pick();
    expect(await screen.findByRole("alert")).toHaveTextContent(QUOTA);
    expect(screen.queryByTestId("video-analysis-input")).toBeNull();
    expect(screen.queryByText(/Tải video của bạn lên/)).toBeNull();
  });

  it("an upload that failed before the draft was taken keeps the button", async () => {
    view(SANDBOX, fake({ upload: vi.fn(async () => Promise.reject(new QdApiError(415, "bad_type", "Juli chỉ nhận video MP4 hoặc MOV."))) }));
    await pick();
    await screen.findByRole("alert");
    await waitFor(() => expect(screen.getByTestId("video-analysis-input")).toBeEnabled());
  });

  it("a seller keeps the upload after one analysis", async () => {
    view(null, fake());
    await pick();
    await waitFor(() => expect(screen.getByTestId("video-analysis-status")).toHaveTextContent("Đã phân tích"));
    await waitFor(() => expect(screen.getByTestId("video-analysis-input")).toBeEnabled());
  });

  it.each([
    ["the masked pin", MASKED],
    ["a sandbox with writes off", SANDBOX_OFF],
  ])("%s has no upload", async (_name, reviewer) => {
    const c = fake();
    view(reviewer, c);
    await waitFor(() => expect(c.list).toHaveBeenCalled());
    await act(async () => undefined);
    expect(screen.queryByTestId("video-analysis-input")).toBeNull();
  });

  it("the client names a used-up upload from the header and keeps the server's sentence", async () => {
    const fetchImpl = vi.fn(
      async () => new Response(JSON.stringify({ detail: QUOTA }), { status: 403, headers: { "X-Juli-Reviewer-Denied": "sandbox_llm_quota" } }),
    );
    await expect(
      uploadVideo({ ...AUTH, fetchImpl: fetchImpl as unknown as typeof fetch }, { kind: "video", runId: RUN_ID }, new File(["abc"], "clip.mp4", { type: "video/mp4" })),
    ).rejects.toMatchObject({ code: "sandbox_llm_quota", message: QUOTA });
    expect(fetchImpl).toHaveBeenCalledTimes(1);
  });
});
