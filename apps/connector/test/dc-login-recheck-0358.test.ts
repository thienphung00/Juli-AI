/**
 * 0.3.58 (GAP-evening-pass-stops-on-dc-login): a Data Center request answered 401 while the page shows
 * the password re-check is that re-check, not a logout. The reader takes 0.3.57's wait, then sends the
 * request once more; with no modal it stays the login stop it always was.
 */
import { describe, expect, it } from "vitest";
import { READER_TEMPLATE_WAIT_MS } from "../src/platforms/shopee/config";
import { type FetchedReaderResponse, pollingWaitFor, type ReaderEnv, type ReaderRequest, runReaderJob } from "../src/platforms/shopee/reader";
import { Pacer } from "../src/platforms/shopee/runner";

const SC = "https://banhang.shopee.vn";
const NOW = Date.UTC(2026, 11, 20, 14, 0, 0);

/** `modal`: after the first 401, the modal shows for this long (ms); undefined = never shows. */
function harness(opts: { modal?: number; pathname?: string; always401?: boolean; passwordWait?: boolean; modalEvery401?: boolean }) {
  let clock = NOW;
  let modalUntil = -1;
  const sent: ReaderRequest[] = [];
  const waits: string[] = [];
  const sleep = async (ms: number) => {
    clock += ms;
  };
  const now = () => clock;
  const env: ReaderEnv = {
    origin: SC,
    pacer: new Pacer({ sleep, now, random: () => 0 }),
    now,
    session: () => ({ SPC_CDS: "s", SPC_CDS_VER: "2" }),
    hasSession: () => true,
    template: (endpoint) =>
      endpoint === "affiliate_conversion" ? { query: { page_num: "1", page_size: "20", purchase_time_s: "1", purchase_time_e: "2" } } : undefined,
    waitFor: pollingWaitFor(sleep, now),
    fetch: async (request): Promise<FetchedReaderResponse> => {
      sent.push(request);
      if (sent.length === 1 || opts.always401) {
        // the page shows the modal a moment after its requests are refused
        // modalEvery401: the modal comes back after every refused request (an endless re-check)
        if (opts.modal !== undefined && (modalUntil < 0 || opts.modalEvery401)) modalUntil = clock + 5_000 + opts.modal;
        return { status: 401, text: async () => "{}" };
      }
      return { status: 200, text: async () => JSON.stringify({ code: 0, data: { list: [], total_count: 0 } }) };
    },
    passwordModalVisible: () => modalUntil >= 0 && clock >= modalUntil - (opts.modal ?? 0) && clock < modalUntil,
    onWaiting: (reason) => {
      waits.push(reason);
    },
    pathname: () => opts.pathname ?? "/datacenter/traffic/overview",
    pause: async () => undefined,
    random: () => 0,
    ...(opts.passwordWait === false ? { passwordWait: false } : {}),
  };
  return { env, sent, waits, elapsed: () => clock - NOW };
}

describe("0.3.58: a Data Center 401 with the password re-check on the page", () => {
  it("takes the re-check wait, then sends the request once more and reads on", async () => {
    const h = harness({ modal: 2 * 60_000 });
    const outcome = await runReaderJob({ id: "affiliate" }, h.env);
    expect(outcome.status).not.toMatch(/^blocked/);
    expect(h.waits).toEqual(["password_modal", "cleared"]);
    expect(h.sent).toHaveLength(2);
    expect(h.sent[1]!.url).toBe(h.sent[0]!.url);
  });

  it("no modal follows the 401: the login stop it always was, after looking for it", async () => {
    const h = harness({});
    const outcome = await runReaderJob({ id: "affiliate" }, h.env);
    expect(outcome).toMatchObject({ status: "blocked_login", detail: "http_401" });
    expect(h.waits).toEqual([]);
    expect(h.sent).toHaveLength(1);
    expect(h.elapsed()).toBeGreaterThanOrEqual(READER_TEMPLATE_WAIT_MS);
  });

  it("a 401 outside /datacenter/ stops at once, as before", async () => {
    const h = harness({ modal: 60_000, pathname: "/portal/web-seller-affiliate/conversion_report" });
    const outcome = await runReaderJob({ id: "affiliate" }, h.env);
    expect(outcome).toMatchObject({ status: "blocked_login", detail: "http_401" });
    expect(h.waits).toEqual([]);
    expect(h.elapsed()).toBeLessThan(READER_TEMPLATE_WAIT_MS);
  });

  it("the retried request is refused again: the login stop (one retry, no loop)", async () => {
    // the modal comes back after every 401: without the one-retry guard this would wait and resend forever
    const h = harness({ modal: 60_000, always401: true, modalEvery401: true });
    const outcome = await runReaderJob({ id: "affiliate" }, h.env);
    expect(outcome).toMatchObject({ status: "blocked_login", detail: "http_401" });
    expect(h.sent).toHaveLength(2);
    expect(h.waits).toEqual(["password_modal", "cleared"]);
  });

  it("the modal is never confirmed: blocked_password_recheck after the one wait", async () => {
    const h = harness({ modal: 60 * 60_000 });
    const outcome = await runReaderJob({ id: "affiliate" }, h.env);
    expect(outcome).toMatchObject({ status: "blocked_password_recheck", detail: "password_modal" });
    expect(h.waits).toEqual(["password_modal"]);
    expect(h.sent).toHaveLength(1);
  });

  it("passwordWait:false (an earlier page's wait went unanswered): no second wait", async () => {
    const h = harness({ modal: 2 * 60_000, passwordWait: false });
    const outcome = await runReaderJob({ id: "affiliate", passwordWait: false }, h.env);
    expect(outcome).toMatchObject({ status: "blocked_password_recheck", detail: "password_modal" });
    expect(h.waits).toEqual([]);
  });
});
