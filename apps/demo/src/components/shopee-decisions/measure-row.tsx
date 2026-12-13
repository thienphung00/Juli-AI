"use client";

import type { ReactNode } from "react";

import { DASH } from "../../lib/shopee-analytics/format";
import { METRIC_NAME, type MetricKey } from "../../lib/metrics";
import { groupText } from "../../lib/shopee-decisions/kind-label";
import type { MeasureVerdict, MeasurementCard } from "../../lib/shopee-decisions/measure-types";
import { finalVerdict } from "../../lib/shopee-decisions/forecast-display";
import { STATE_TONE, canOptimize, dataDaysPct, dataDaysText, dayMonth, isClosed, stateText } from "../../lib/shopee-decisions/measure-lifecycle";
import { MetricChip, Shift } from "../metrics/metric-chip";
import { TextChip } from "../shopee-analytics/text-chip";
import { ActualLines, AdsActualLines } from "./forecast-lines";

/**
 * One Đo lường row, shared by Shopee and TikTok (D153: same screens). Presentation only: the host
 * supplies the link component, the "Tối ưu" action and read-only; TikTok-only lines go in `extra`.
 */

export const VERDICT_LABEL: Record<MeasureVerdict, string> = { dang_do: "Đang đo", trong_khoang: "Trong khoảng", duoi_khoang: "Dưới khoảng", vuot_khoang: "Vượt khoảng", chua_ket_luan: "Chưa kết luận" };
export const VERDICT_TONE: Record<MeasureVerdict, "flat" | "up" | "down" | "info"> = { dang_do: "flat", trong_khoang: "up", duoi_khoang: "down", vuot_khoang: "info", chua_ket_luan: "flat" };
const METRICS = new Set<string>(["views", "ctr", "ctor", "aov", "orders", "gmv", "margin"]);

export type MeasureLink = (props: { readonly href: string; readonly className?: string; readonly children: ReactNode }) => ReactNode;

export function MeasureRow({
  c,
  name,
  readOnly,
  titleHref,
  link,
  onOptimize,
  extra,
}: {
  readonly c: MeasurementCard;
  readonly name: string | null;
  readonly readOnly: boolean;
  readonly titleHref: string;
  readonly link: MeasureLink;
  readonly onOptimize: () => void;
  readonly extra?: ReactNode;
}) {
  const final = finalVerdict(c.actual);
  const pct = dataDaysPct(c);
  return (
    <li className="sd-dl-row" data-frozen={c.frozen ? "true" : undefined} data-testid={`sd-dl-${c.card_id}`}>
      <div className="sd-dl-row__head">
        <div className="sd-dl-row__main">
          <span className="sd-th-row__group">{groupText(c)}</span>
          {link({ className: "sd-th-row__title", href: titleHref, children: c.title })}
          <span className="sd-th-row__product">
            {name ? `${name} · ` : ""}
            {dayMonth(c.started)} – {dayMonth(c.ends)}
          </span>
        </div>
        {c.state ? (
          <span data-testid={`sd-dl-state-${c.card_id}`}>
            <TextChip tone={STATE_TONE[c.state]}>
              {stateText(c)}
              {c.state_since ? ` · ${dayMonth(c.state_since)}` : ""}
            </TextChip>
          </span>
        ) : null}
        <span data-testid={`sd-dl-verdict-${c.card_id}`}>
          {c.reverted ? <TextChip tone="flat">Đã hoàn tác</TextChip> : <TextChip tone={VERDICT_TONE[c.verdict]}>{final ?? VERDICT_LABEL[c.verdict]}</TextChip>}
        </span>
      </div>
      <div className="sd-dl-row__grid">
        <div className="sd-dl-days">
          <span>Ngày đo</span>
          <b data-testid={`sd-dl-days-${c.card_id}`}>{dataDaysText(c)}</b>
          <div className="sd-dl-bar">
            <div className="sd-dl-bar__fill" style={{ width: `${pct}%` }} />
          </div>
        </div>
        <div className="sd-dl-range" data-testid={`sd-dl-actual-${c.card_id}`}>
          {c.ads_actual ? (
            <AdsActualLines ads={c.ads_actual} testId={`sd-dl-ads-${c.card_id}`} />
          ) : (
            <ActualLines actual={c.actual} showVerdict={false} measurement={{ label: c.label, measured_with: c.measured_with }} testId={`sd-dl-ac-${c.card_id}`} />
          )}
        </div>
        <div className="sd-dl-metrics">
          {c.metrics
            .filter((m) => METRICS.has(m.metric))
            .map((m) => (
              <span className="sd-dl-metric" key={m.metric}>
                <MetricChip metric={m.metric as MetricKey}>{METRIC_NAME[m.metric as MetricKey]}</MetricChip>
                {m.change_pct === null ? <span data-testid={`sd-dl-shift-${c.card_id}-${m.metric}`}>{DASH}</span> : <Shift pct={m.change_pct} />}
              </span>
            ))}
        </div>
      </div>
      {extra}
      {c.state === "overdue" && c.can_replan ? (
        <div className="sd-dl-opt">
          {link({ className: "sa-btn", href: titleHref, children: "Sửa kế hoạch" })}
        </div>
      ) : null}
      {isClosed(c) ? (
        <span className="sd-th-row__product" data-testid={`sd-dl-closed-${c.card_id}`}>
          {`Đóng ${dayMonth(c.closed_at)}`}
        </span>
      ) : null}
      {canOptimize(c) ? (
        <div className="sd-dl-opt" data-testid={`sd-dl-opt-${c.card_id}`}>
          <button className="sa-btn sa-btn--primary" disabled={readOnly} onClick={onOptimize} type="button">
            Tối ưu
          </button>
        </div>
      ) : null}
    </li>
  );
}

/** Open cards, then the closed ones under h3 "Đã đóng": a card is in exactly one list. */
export function MeasureLists({ cards, row }: { readonly cards: readonly MeasurementCard[]; readonly row: (c: MeasurementCard) => ReactNode }) {
  const open = cards.filter((c) => !isClosed(c));
  const closed = cards.filter(isClosed);
  return (
    <>
      <ul className="sd-dl-list" data-testid="sd-do-luong">
        {open.map(row)}
      </ul>
      {closed.length ? (
        <section aria-label="Đã đóng">
          <h3 className="sd-dl-closed-title">Đã đóng</h3>
          <ul className="sd-dl-list" data-testid="sd-dl-closed">
            {closed.map(row)}
          </ul>
        </section>
      ) : null}
    </>
  );
}
