// R0-password-modal-wait (Q169, owner yes): on Seller Centre's password re-check modal a reader
// waits (looks only: it never types or clicks) up to PASSWORD_MODAL_WAIT_MS for the seller to
// confirm in the open tab, then goes on in the same run; when the modal stays it stops as before
// (blocked_password_recheck:password_modal). The clock is the harness's own (fake) clock.
import { describe, expect, it } from "vitest";
import { PASSWORD_MODAL_WAIT_MS } from "../src/platforms/shopee/config";
import { isPageMessage } from "../src/platforms/shopee/content/messages";
import { runLine } from "../src/platforms/shopee/popup/guide";
import {
  type FetchedReaderResponse,
  pollingWaitFor,
  type ReaderEnv,
  type ReaderRequest,
  runReaderJob,
} from "../src/platforms/shopee/reader";
import { Pacer } from "../src/platforms/shopee/runner";
import type { ReaderSchedule } from "../src/platforms/shopee/background/state";

const SC = "https://banhang.shopee.vn";
const NOW = Date.UTC(2026, 11, 17, 3, 0, 0);
const DAYS = ["2026-12-16"];

function harness(modalFor: number) {
  let clock = NOW;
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
    // the page makes its own key-metrics call once the modal is gone
    template: (endpoint) => (clock - NOW >= modalFor && endpoint === "shop_key_metrics" ? { query: {} } : undefined),
    waitFor: pollingWaitFor(sleep, now),
    fetch: async (request): Promise<FetchedReaderResponse> => {
      sent.push(request);
      return { status: 200, text: async () => JSON.stringify({ code: 0, data: {} }) };
    },
    passwordModalVisible: () => clock - NOW < modalFor,
    onWaiting: (reason) => {
      waits.push(reason);
    },
    pathname: () => "/datacenter/overview",
    pause: async () => undefined,
    random: () => 0,
  };
  return { env, sent, waits, elapsed: () => clock - NOW };
}

describe("R0-password-modal-wait: a bounded wait on the password re-check", () => {
  it("is ten minutes (0.3.57, GAP-password-recheck-per-page)", () => {
    expect(PASSWORD_MODAL_WAIT_MS).toBe(10 * 60_000);
  });

  it("the seller confirms within the wait: the same job reads on, and Juli is told it waited", async () => {
    const h = harness(60_000);
    const outcome = await runReaderJob({ id: "shop_totals", days: DAYS }, h.env);
    expect(outcome.status).not.toBe("blocked_password_recheck");
    expect(h.sent.length).toBeGreaterThan(0);
    expect(h.waits).toEqual(["password_modal", "cleared"]); // F2: the scheduler drops the wait
  });

  it("the modal stays: the job stops as before, after the whole wait and with nothing sent", async () => {
    const h = harness(Number.POSITIVE_INFINITY);
    const outcome = await runReaderJob({ id: "shop_totals", days: DAYS }, h.env);
    expect(outcome).toMatchObject({ status: "blocked_password_recheck", detail: "password_modal" });
    expect(h.sent).toEqual([]);
    expect(h.elapsed()).toBeGreaterThanOrEqual(PASSWORD_MODAL_WAIT_MS);
  });

  it("0.3.57: a job told not to wait (passwordWait false) stops at once on the modal, with no wait note", async () => {
    const h = harness(Number.POSITIVE_INFINITY);
    const outcome = await runReaderJob({ id: "shop_totals", days: DAYS, passwordWait: false }, h.env);
    expect(outcome).toMatchObject({ status: "blocked_password_recheck", detail: "password_modal" });
    expect(h.waits).toEqual([]);
    expect(h.elapsed()).toBeLessThan(60_000);
  });

  it("0.3.57: passwordWait false changes nothing when there is no modal", async () => {
    const h = harness(0);
    const outcome = await runReaderJob({ id: "shop_totals", days: DAYS, passwordWait: false }, h.env);
    expect(outcome.status).not.toBe("blocked_password_recheck");
    expect(h.waits).toEqual([]);
  });

  it("0.3.57 boundary: the page code that watches the modal never types, fills or dispatches input", () => {
    const sources = import.meta.glob(["../src/platforms/shopee/page/hook.ts", "../src/platforms/shopee/reader.ts"], {
      query: "?raw",
      import: "default",
      eager: true,
    }) as Record<string, string>;
    expect(Object.keys(sources)).toHaveLength(2);
    for (const text of Object.values(sources)) {
      expect(text).not.toMatch(/dispatchEvent\(|new (Keyboard|Input)Event|execCommand\(|\.value\s*=[^=]/);
    }
  });

  it("0.3.57 (owner: no popup text): while a reader waits on the password modal the popup says nothing about it", () => {
    const readers = {
      run: { day: "2026-12-17", startedAt: NOW, index: 0, jobs: [{ id: "shop_totals" }], outcomes: {}, current: { tabId: 1, openedAt: NOW, waiting: { reason: "password_modal", at: NOW } } },
    } as unknown as ReaderSchedule;
    const line = runLine(readers, NOW) ?? "";
    expect(line).not.toMatch(/mật khẩu|chờ bạn/i);
    // the ordinary progress line, the same as with no modal
    const plain = { run: { ...readers.run, current: { tabId: 1, openedAt: NOW } } } as unknown as ReaderSchedule;
    expect(line).toBe(runLine(plain, NOW));
  });

  it("the page's wait note reaches the content script (a known message kind)", () => {
    const self = {};
    const event = { source: self, origin: SC, data: { channel: "c", kind: "reader-waiting", reason: "password_modal" } };
    expect(isPageMessage(event, self, SC, "c")).toBe(true);
  });
});
