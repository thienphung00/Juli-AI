"use client";

import { useEffect } from "react";

import { groupText } from "../../lib/shopee-decisions/model";
import { DASH } from "../../lib/shopee-analytics/format";
import { useResource } from "../../lib/shopee-analytics/use-resource";
import { METRIC_NAME, type MetricKey } from "../../lib/metrics";
import { useReco } from "../../lib/shopee-decisions/context";
import type { MeasureVerdict, MeasurementCard } from "../../lib/shopee-decisions/types";
import { MetricChip, Shift } from "../metrics/metric-chip";
import { TextChip } from "../shopee-analytics/ui";
import { finalVerdict } from "../../lib/shopee-decisions/forecast-display";
import { openChatWithCard } from "../../lib/shopee-decisions/chat-handoff";
import { STATE_LABEL, STATE_TONE, buildOptimizePayload, canOptimize, dataDaysPct, dataDaysText, dayMonth, isClosed } from "../../lib/shopee-decisions/measure-lifecycle";
import { ActualLines, AdsActualLines } from "./forecast-lines";
import { NavLink, RecoState } from "./ui";

/**
 * Quyết định › Đo lường: per measuring / finished card the days measured, Thực tế against hiện tại per
 * metric (one amount, no range), the metric change and the final verdict, "đo chung với …" for a group; a finished card also gets the
 * one Tối ưu button (to the open Chat); closed cards sit in the closed list. Data comes through the host's RecoApi (seller, Ops, reviewer sample shop read-only).
 */

const VERDICT_LABEL: Record<MeasureVerdict, string> = { dang_do: "Đang đo", trong_khoang: "Trong khoảng", duoi_khoang: "Dưới khoảng", vuot_khoang: "Vượt khoảng", chua_ket_luan: "Chưa kết luận" };
const VERDICT_TONE: Record<MeasureVerdict, "flat" | "up" | "down" | "info"> = { dang_do: "flat", trong_khoang: "up", duoi_khoang: "down", vuot_khoang: "info", chua_ket_luan: "flat" };
const METRICS = new Set<string>(["views", "ctr", "ctor", "aov", "orders", "gmv", "margin"]);

function Row({ c, name, readOnly }: { readonly c: MeasurementCard; readonly name: string | null; readonly readOnly: boolean }) {
  const host = useReco();
  const final = finalVerdict(c.actual);
  const pct = dataDaysPct(c);
  const send = () => (host.openChat ?? ((p) => openChatWithCard(p, host.navigate)))(buildOptimizePayload(c, name));
  return (
    <li className="sd-dl-row" data-testid={`sd-dl-${c.card_id}`}>
      <div className="sd-dl-row__head">
        <div className="sd-dl-row__main">
          <span className="sd-th-row__group">{groupText(c)}</span>
          <NavLink className="sd-th-row__title" href={host.href({ the: c.card_id })}>
            {c.title}
          </NavLink>
          <span className="sd-th-row__product">
            {name ? `${name} · ` : ""}
            {dayMonth(c.started)} – {dayMonth(c.ends)}
          </span>
        </div>
        {c.state ? (
          <span data-testid={`sd-dl-state-${c.card_id}`}>
            <TextChip tone={STATE_TONE[c.state]}>
              {STATE_LABEL[c.state]}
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
      {c.state === "qua_han" && c.can_replan ? (
        <div className="sd-dl-opt">
          <NavLink className="sa-btn" href={host.href({ the: c.card_id })}>
            Sửa kế hoạch
          </NavLink>
        </div>
      ) : null}
      {isClosed(c) ? (
        <span className="sd-th-row__product" data-testid={`sd-dl-closed-${c.card_id}`}>
          {[`Đóng ${dayMonth(c.closed_at)}`, c.closed_reason].filter(Boolean).join(" · ")}
        </span>
      ) : null}
      {canOptimize(c) ? (
        <div className="sd-dl-opt" data-testid={`sd-dl-opt-${c.card_id}`}>
          <button className="sa-btn sa-btn--primary" disabled={readOnly} onClick={send} type="button">
            Tối ưu
          </button>
        </div>
      ) : null}
    </li>
  );
}

export function DoLuongView({ onCount }: { readonly onCount?: (n: number) => void }) {
  const host = useReco();
  const readOnly = !!host.readOnly;
  const res = useResource(() => host.reco.measurements(), `${host.shopKey}|do-luong`);
  const names = useResource(async () => new Map((await (host.products?.() ?? Promise.resolve([]))).map((p) => [p.id, p.name])), `${host.shopKey}|products`);
  const count = res.status === "ready" ? res.data.cards.length : null;
  useEffect(() => {
    if (count !== null) onCount?.(count);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [count]);
  return (
    <RecoState resource={res}>
      {(data) => {
        const open = data.cards.filter((c) => !isClosed(c));
        const closed = data.cards.filter(isClosed);
        const row = (c: MeasurementCard) => <Row c={c} key={c.card_id} name={(names.status === "ready" && c.product_id ? names.data.get(c.product_id) : null) ?? null} readOnly={readOnly} />;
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
      }}
    </RecoState>
  );
}
