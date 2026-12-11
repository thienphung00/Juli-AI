"use client";

import type { WorkflowRunListItem } from "@juli/contracts";
import { useMemo, useState } from "react";

import type { CardView } from "../../lib/quyet-dinh/card-model";
import {
  CONFIRMED_AT,
  confirmedWriteLine,
  MEASURE_NO_READING,
  MEASURE_SANDBOX_LOADING,
  MEASURE_WAITING,
  bandMetricLabel,
} from "../../lib/quyet-dinh/copy";
import { useSandboxReviewer } from "../../lib/reviewer/mode";
import { buildTiktokMeasureEntries, type TiktokClosedSource, type TiktokMeasureEntry } from "../../lib/quyet-dinh/measure-adapter";
import { buildOptimizePayload } from "../../lib/shopee-decisions/measure-lifecycle";
import { openChatWithCard } from "../../lib/shopee-decisions/chat-handoff";
import {
  EXTERNAL_CHANGE_TITLE,
  breachSentence,
  externalChangeLines,
  finalBox,
  measureHead,
  tabOfStage,
  type MeasureTab,
} from "../../lib/quyet-dinh/measure-model";
import type { Measurement } from "../../lib/quyet-dinh/p10-types";
import type { ReasonChoice } from "../../lib/quyet-dinh/reasons";
import { isTerminalRun } from "../../lib/quyet-dinh/run-model";
import { addDays, vnDate, vnTime } from "../../lib/quyet-dinh/timeline";
import type { RevertQuestion, RunChanges } from "../../lib/quyet-dinh/types";
import { num } from "../../lib/vn-format";
import type { CardLifecycle } from "../../lib/quyet-dinh/lifecycle";
import { MeasureLists, MeasureRow } from "../shopee-decisions/measure-row";
import { ReasonDialog, revertDialogBody } from "./reason-dialog";
import { ConflictBox } from "./run-panel";
import { useHideRefused, useReadOnly, useRunControl, useSellerHref, useWriteControl } from "../seller-view-context";

/**
 * Đo lường (ADR-109 Amendment 1 d.6; `Measure.dc.html`, `Day7.dc.html`,
 * `Day14.dc.html`). Tabs Ngày 0 / Ngày 7 · kiểm tra / Ngày 14 · chốt hold
 * each measured run at its `measurement.stage` (contract §6). A run panel:
 * the target and the allowed band, then per stage the waiting line, the
 * day-7 check (within → nothing to do; outside → "Hoàn tác?") or the day-14
 * verdict. Until P10-B's measurement endpoint exists a run shows the
 * completion-based waiting line (P8-F behaviour).
 */

export type ChangesState =
  | { readonly status: "loading" }
  | { readonly status: "error" }
  | { readonly status: "ready"; readonly changes: RunChanges };

export type MeasurementState =
  | { readonly status: "loading" }
  | { readonly status: "error" }
  | { readonly status: "ready"; readonly measurement: Measurement | null };

export interface RevertActionState {
  readonly busy: boolean;
  readonly error: string | null;
  readonly conflict: string | null;
  readonly revertRunId: string | null;
  readonly kept: boolean;
}

export const IDLE_REVERT: RevertActionState = { busy: false, error: null, conflict: null, revertRunId: null, kept: false };

/** A run that finished normally (it may have written); revert runs drop out once their changes load.
 * P61-B: a run that only wrote to the test shop changed nothing on the seller's shop, so it has
 * nothing to measure and is not listed in Đo lường. */
export function isExecutedRun(run: WorkflowRunListItem): boolean {
  return run.status === "completed" && run.stop_reason === "final_response" && run.simulated !== true;
}

/** P67 (D75 Q2): on the sandbox shop, every finished run whose TikTok write TikTok confirmed. */
export function isConfirmedSandboxWrite(run: WorkflowRunListItem): boolean {
  // P70: whatever a later step did (declined, expired, failed), a finished run whose
  // write TikTok confirmed is listed.
  return isTerminalRun(run) && Boolean(run.confirmed_write);
}

/** "TikTok xác nhận lúc 12:43 23/10/2026" for a confirmed write. */
export function confirmedAtLine(iso: string | null | undefined): string | null {
  if (!iso) return null;
  const time = vnTime(iso).slice(0, 5);
  return time ? CONFIRMED_AT(time, vnDate(iso)) : null;
}

export function measurementLine(completedAt: string | null, nowMs: number | null): string {
  if (!completedAt) return MEASURE_NO_READING;
  const day7 = addDays(completedAt, 7);
  if (!day7) return MEASURE_NO_READING;
  if (nowMs === null || nowMs < Date.parse(day7)) return MEASURE_WAITING(vnDate(day7));
  return MEASURE_NO_READING;
}

/** A P8 day-7 breach (no measurement endpoint yet): "CTR lệch −4,8 % (ngưỡng ±3 %)". */
export function breachLine(breach: RevertQuestion["breaches"][number]): string {
  const sign = breach.impact_pct >= 0 ? "+" : "−";
  return `${bandMetricLabel(breach.metric)} lệch ${sign}${num(Math.abs(breach.impact_pct), 1)} % (ngưỡng ±${num(breach.band_pct, breach.band_pct % 1 ? 1 : 0)} %)`;
}

export interface MeasureItem {
  readonly run: WorkflowRunListItem;
  readonly card: CardView | null;
  readonly changes: ChangesState | undefined;
  readonly measurement: MeasurementState | undefined;
  readonly question: RevertQuestion | null;
  readonly action: RevertActionState;
}

export function itemTab(item: MeasureItem): MeasureTab {
  return item.measurement?.status === "ready" && item.measurement.measurement
    ? tabOfStage(item.measurement.measurement.stage)
    : "d0";
}

export function measureTitle(items: readonly MeasureItem[], tab: MeasureTab): string {
  const first = items.find((item) => itemTab(item) === tab);
  const m = first?.measurement?.status === "ready" ? first.measurement.measurement : null;
  if (m) return measureHead(m).headline;
  if (tab === "d0") return "Đang chờ dữ liệu sau khi áp dụng";
  if (tab === "d7") return "Ngày 7: kiểm tra sơ bộ";
  return "Ngày 14: kết quả đã chốt";
}

export function defaultTab(items: readonly MeasureItem[]): MeasureTab {
  const tabs = items.map(itemTab);
  if (tabs.includes("d7")) return "d7";
  if (tabs.includes("d0")) return "d0";
  if (tabs.includes("d14")) return "d14";
  return "d0";
}

export function DoLuongPanel({
  items,
  onRevert,
  onKeep,
  onOpenRun,
  loading = false,
  lifecycleFor,
  closedCards = [],
}: {
  /** Batch 9 (D418): the run's card state (TikTok cards); absent in the sample. */
  readonly lifecycleFor?: (run: WorkflowRunListItem) => CardLifecycle | null;
  readonly items: readonly MeasureItem[];
  readonly onRevert: (item: MeasureItem, choice: ReasonChoice) => void;
  readonly onKeep: (item: MeasureItem) => void;
  readonly onOpenRun: (runId: string) => void;
  /** Closed cards whose run is not listed; a card already listed above is not repeated. */
  readonly closedCards?: readonly TiktokClosedSource[];
  /** P67: the runs are still loading -- the sandbox reviewer never reads "Chưa có lượt chạy nào…" then. */
  readonly loading?: boolean;
}) {
  const sandboxShop = useSandboxReviewer();
  const readOnly = useReadOnly();
  const sellerHref = useSellerHref();
  const entries = useMemo(
    () =>
      buildTiktokMeasureEntries(
        items.map((item) => ({
          run: item.run,
          card: item.card,
          measurement: !sandboxShop && item.measurement?.status === "ready" ? item.measurement.measurement : null,
          lifecycle: lifecycleFor?.(item.run) ?? null,
        })),
        closedCards,
        sandboxShop,
      ),
    [items, closedCards, lifecycleFor, sandboxShop],
  );
  const itemOf = (runId: string | null) => items.find((item) => item.run.id === runId) ?? null;
  const total = entries.length;
  if (sandboxShop && loading && items.length === 0) {
    return (
      <div className="qv-empty" data-testid="measure-list">
        <p>{MEASURE_SANDBOX_LOADING}</p>
      </div>
    );
  }
  if (total === 0) {
    return (
      <div className="qv-empty" data-testid="measure-list">
        <p>Chưa có lượt chạy nào ghi thay đổi lên TikTok Shop.</p>
      </div>
    );
  }
  const row = (entry: TiktokMeasureEntry) => {
    const item = itemOf(entry.runId);
    const c = entry.card;
    return (
      <MeasureRow
        c={c}
        extra={item ? <RowExtra entry={entry} item={item} onKeep={() => onKeep(item)} onOpenRun={onOpenRun} onRevert={(choice) => onRevert(item, choice)} /> : null}
        key={c.card_id}
        link={(l) => (
          <a
            className={l.className}
            href={l.href}
            onClick={(event) => {
              if (!entry.runId) return;
              event.preventDefault();
              onOpenRun(entry.runId);
            }}
          >
            {l.children}
          </a>
        )}
        name={item?.run.product_name ?? null}
        onOptimize={() => openChatWithCard(buildOptimizePayload(c, item?.run.product_name ?? null))}
        readOnly={readOnly}
        titleHref={sellerHref(`/decisions?tab=dang-thuc-hien${entry.runId ? `&run=${entry.runId}` : ""}`)}
      />
    );
  };
  const byId = new Map(entries.map((e) => [e.card.card_id, e]));
  return (
    <div className="qv-dl" data-testid="measure-list">
      <MeasureLists cards={entries.map((e) => e.card)} row={(c) => row(byId.get(c.card_id)!)} />
    </div>
  );
}

/** TikTok-only lines of a row: metrics Shopee lacks, listing quality, the external-change note and Hoàn tác. */
function RowExtra({
  entry,
  item,
  onRevert,
  onKeep,
  onOpenRun,
}: {
  readonly entry: TiktokMeasureEntry;
  readonly item: MeasureItem;
  readonly onRevert: (choice: ReasonChoice) => void;
  readonly onKeep: () => void;
  readonly onOpenRun: (runId: string) => void;
}) {
  const sellerHref = useSellerHref();
  const write = useWriteControl();
  const revertControl = useRunControl();
  const hideRefused = useHideRefused();
  const sandboxShop = useSandboxReviewer();
  const { run, card, action } = item;
  const [dialog, setDialog] = useState(false);
  const m = !sandboxShop && item.measurement?.status === "ready" ? item.measurement.measurement : null;
  const changes = item.changes?.status === "ready" ? item.changes.changes : null;
  const labels = changes && changes.changes.length > 0 ? changes.changes.map((c) => c.label) : (card?.changeLabels ?? []);
  const written = sandboxShop ? (run.confirmed_write ?? null) : null;
  // P66: a sandbox reviewer is never offered Hoàn tác on a run it did not start.
  const canRevert =
    run.started_by_viewer !== false &&
    // A created product or promotion has no "before" to restore.
    (written === null || written.kind === "listing_edit") &&
    card?.executor !== "seller_center" &&
    (changes ? changes.revert.available && !changes.reverts_run_id : true);
  const outside = m?.stage === "day7" && m.day7 !== null && m.day7.within_band === false;
  const answered: "revert" | "keep" | null = action.revertRunId ? "revert" : action.kept ? "keep" : null;
  const ask = (outside && !answered) || (!m && item.question && !answered);
  const box = m ? finalBox(m) : null;
  const revertButton = (
    <button className="qv-btn qv-btn--secondary" onClick={() => setDialog(true)} type="button" {...revertControl(action.busy)}>
      Hoàn tác
    </button>
  );
  const showRevert = canRevert && !hideRefused && !action.revertRunId;
  return (
    <div className="qv-run__body" data-run-id={run.id} data-testid="measure-panel">
      {entry.extraLines.length > 0 ? (
        <ul className="sd-dl-extra" data-testid="measure-extra">
          {entry.extraLines.map((line, i) => (
            <li key={`${i}-${line}`}>{line}</li>
          ))}
        </ul>
      ) : null}
      {entry.quality ? (
        <div data-testid="listing-quality">
          <strong>{entry.quality.headline}</strong>
          {entry.quality.before ? <div>{entry.quality.before}</div> : null}
          {entry.quality.checked ? <div data-testid="listing-quality-checked">{entry.quality.checked}</div> : null}
          {entry.quality.after ? <div>{entry.quality.after}</div> : null}
        </div>
      ) : null}
      {written ? (
        <div className="sd-th-row__product" data-testid="confirmed-write">
          {[confirmedWriteLine(written), confirmedAtLine(written.confirmed_at ?? run.completed_at)].filter(Boolean).join(" · ")}
        </div>
      ) : null}
      {m ? <ExternalNote m={m} /> : null}
      {ask ? (
        <div className="qv-orange qv-ask" data-testid="day7-ask">
          <div className="qv-orange__title">Hoàn tác?</div>
          <div className="qv-orange__text">
            {m ? breachSentence(m) : item.question!.breaches.map(breachLine).join(" · ") + "."} Juli không tự hoàn tác, bạn quyết định.
          </div>
          <div className="qv-buttons">
            {canRevert && !hideRefused ? (
              <button className="qv-btn qv-btn--primary" onClick={() => setDialog(true)} type="button" {...revertControl(action.busy)}>
                Hoàn tác
              </button>
            ) : null}
            {hideRefused ? null : (
              <button className="qv-btn qv-btn--secondary" onClick={onKeep} type="button" {...write(action.busy)}>
                Giữ thay đổi
              </button>
            )}
          </div>
        </div>
      ) : null}
      {action.revertRunId ? (
        <div className="qv-reverted" role="status">
          <span>
            Đã tạo lượt chạy hoàn tác: khôi phục {labels.join(" và ") || "nội dung"} cũ, bạn xác nhận trước khi Juli ghi. Kết quả đo của
            thay đổi này dừng lại.
          </span>
          <a
            className="qv-link"
            href={sellerHref(`/decisions?tab=dang-thuc-hien&run=${action.revertRunId}`)}
            onClick={(event) => {
              event.preventDefault();
              onOpenRun(action.revertRunId!);
            }}
          >
            Xem ở Đang thực hiện ›
          </a>
        </div>
      ) : null}
      {action.kept ? (
        <div className="qv-grey" role="status">
          Bạn giữ thay đổi. Juli tiếp tục đo tới ngày 14.
        </div>
      ) : null}
      {action.conflict ? <ConflictBox message={action.conflict} /> : null}
      {action.error ? (
        <p className="qv-inline-error" role="alert">
          {action.error}
        </p>
      ) : null}
      {!ask && showRevert && (box ? box.offerRevert : true) ? <div className="qv-measure__foot">{revertButton}</div> : null}
      <ReasonDialog
        body={revertDialogBody(labels, card?.title ?? run.product_name)}
        mode="revert"
        onCancel={() => setDialog(false)}
        onSubmit={(choice) => {
          setDialog(false);
          onRevert(choice);
        }}
        open={dialog}
      />
    </div>
  );
}

/** P23 (D30.4): the measurement overlaps a change made outside Juli — Juli does not take the credit. */
function ExternalNote({ m }: { readonly m: Measurement }) {
  const lines = externalChangeLines(m);
  if (!lines) return null;
  return (
    <div className="qv-external" data-testid="external-change" role="note">
      <span className="qv-external__title">{EXTERNAL_CHANGE_TITLE}</span>
      {lines.length > 0 ? (
        <ul>
          {lines.map((line, i) => (
            <li key={`${i}-${line}`}>{line}</li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

